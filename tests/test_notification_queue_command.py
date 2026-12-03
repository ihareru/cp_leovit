
import uuid

from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest

from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import OperationalError, transaction
from django.utils import timezone

from apps.notifications.backends.activesync import (
    ActiveSyncError,
)
from apps.notifications.models import EmailNotification
from apps.notifications.queue import (
    NotificationRecoveryResult,
)
from apps.notifications.worker import (
    NotificationProcessingResult,
)


pytestmark = pytest.mark.django_db(transaction=True)


COMMAND_NAME = "process_notification_queue"

COMMAND_MODULE = (
    "apps.notifications.management.commands."
    "process_notification_queue"
)


@pytest.fixture(autouse=True)
def notification_settings(settings):
    settings.EMAIL_BACKEND = (
        "django.core.mail.backends.locmem.EmailBackend"
    )

    settings.EMAIL_NOTIFICATION_PROCESSING_TIMEOUT = 300

    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = [
        60,
        300,
        900,
        3600,
    ]


@pytest.fixture
def create_notification():
    def factory(**overrides):
        data = {
            "ticket_number": 1,
            "event": (
                EmailNotification.Event.TICKET_CREATED
            ),
            "recipient": "it@example.com",
            "subject": "Проверка management command",
            "body": "Тест обработки очереди.",
            "deduplication_key": (
                f"test:command:{uuid.uuid4()}"
            ),
            "status": EmailNotification.Status.PENDING,
            "attempts": 0,
            "max_attempts": 5,
            "next_attempt_at": timezone.now(),
        }

        data.update(overrides)

        return EmailNotification.objects.create(
            **data
        )

    return factory


@pytest.fixture
def create_stale_notification(create_notification):
    def factory(**overrides):
        data = {
            "status": EmailNotification.Status.PROCESSING,
            "attempts": 1,
            "next_attempt_at": None,
            "processing_started_at": (
                timezone.now()
                - timedelta(seconds=600)
            ),
            "processing_token": uuid.uuid4(),
        }

        data.update(overrides)

        return create_notification(**data)

    return factory


def run_command(**options):
    stdout = StringIO()
    stderr = StringIO()

    call_command(
        COMMAND_NAME,
        stdout=stdout,
        stderr=stderr,
        **options,
    )

    return stdout.getvalue(), stderr.getvalue()


def test_empty_queue():
    stdout, stderr = run_command()

    assert "Обработано уведомлений: 0" in stdout
    assert "SENT: 0" in stdout
    assert "Нет готовых" in stdout
    assert stderr == ""


def test_command_sends_pending_notification(
    create_notification,
    mailoutbox,
):
    notification = create_notification()

    stdout, _ = run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert notification.attempts == 1
    assert notification.sent_at is not None
    assert len(mailoutbox) == 1
    assert "SENT: 1" in stdout


def test_command_sends_multiple_notifications(
    create_notification,
    mailoutbox,
):
    for _ in range(3):
        create_notification()

    stdout, _ = run_command()

    assert len(mailoutbox) == 3
    assert "Обработано уведомлений: 3" in stdout
    assert "SENT: 3" in stdout


def test_command_respects_processing_limit(
    create_notification,
    mailoutbox,
):
    for _ in range(3):
        create_notification()

    stdout, _ = run_command(limit=2)

    assert len(mailoutbox) == 2

    assert EmailNotification.objects.filter(
        status=EmailNotification.Status.PENDING,
    ).count() == 1

    assert "Обработано уведомлений: 2" in stdout
    assert "Достигнут лимит" in stdout


def test_future_notification_is_not_processed(
    create_notification,
    mailoutbox,
):
    notification = create_notification(
        next_attempt_at=(
            timezone.now()
            + timedelta(hours=1)
        ),
    )

    stdout, _ = run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.PENDING
    )

    assert notification.attempts == 0
    assert len(mailoutbox) == 0
    assert "Обработано уведомлений: 0" in stdout


def test_due_retry_is_processed(
    create_notification,
    mailoutbox,
):
    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=2,
    )

    run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert notification.attempts == 3
    assert len(mailoutbox) == 1


def test_command_recovers_stale_notification(
    create_stale_notification,
    mailoutbox,
):
    notification = create_stale_notification()

    stdout, _ = run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.RETRY
    )

    assert notification.attempts == 1
    assert notification.processing_token is None
    assert len(mailoutbox) == 0

    assert (
        "recovered=1, retry=1, failed=0"
        in stdout
    )


def test_recovery_with_exhausted_attempts(
    create_stale_notification,
):
    notification = create_stale_notification(
        attempts=5,
    )

    stdout, _ = run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.FAILED
    )

    assert (
        "recovered=1, retry=0, failed=1"
        in stdout
    )


def test_command_respects_recovery_limit(
    create_stale_notification,
):
    for _ in range(3):
        create_stale_notification()

    stdout, _ = run_command(
        recovery_limit=2,
    )

    assert EmailNotification.objects.filter(
        status=EmailNotification.Status.PROCESSING,
    ).count() == 1

    assert (
        "recovered=2, retry=2, failed=0"
        in stdout
    )


def test_recent_processing_is_not_recovered(
    create_stale_notification,
):
    notification = create_stale_notification(
        processing_started_at=timezone.now(),
    )

    run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.PROCESSING
    )


def test_recovery_runs_before_processing():
    order = []

    def recover(**kwargs):
        order.append("recover")

        return NotificationRecoveryResult()

    def process():
        order.append("process")

        return NotificationProcessingResult.EMPTY

    with (
        patch(
            f"{COMMAND_MODULE}.recover_stale_notifications",
            side_effect=recover,
        ),
        patch(
            f"{COMMAND_MODULE}.process_next_notification",
            side_effect=process,
        ),
    ):
        run_command()

    assert order == [
        "recover",
        "process",
    ]


def test_command_handles_delivery_failure(
    create_notification,
):
    notification = create_notification()

    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=ActiveSyncError(
            "ActiveSync HTTP error: 503"
        ),
    ):
        stdout, _ = run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.RETRY
    )

    assert "RETRY: 1" in stdout


def test_command_handles_final_failure(
    create_notification,
):
    notification = create_notification(
        max_attempts=1,
    )

    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=OSError(),
    ):
        stdout, _ = run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.FAILED
    )

    assert "FAILED: 1" in stdout


def test_command_continues_after_delivery_failure(
    create_notification,
    mailoutbox,
):
    first = create_notification(
        next_attempt_at=(
            timezone.now()
            - timedelta(minutes=2)
        ),
    )

    second = create_notification()

    from apps.notifications.delivery import (
        send_notification,
    )

    def send(item):
        if item.pk == first.pk:
            raise OSError("Temporary failure")

        return send_notification(item)

    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=send,
    ):
        stdout, _ = run_command()

    first.refresh_from_db()
    second.refresh_from_db()

    assert first.status == (
        EmailNotification.Status.RETRY
    )

    assert second.status == (
        EmailNotification.Status.SENT
    )

    assert len(mailoutbox) == 1
    assert "SENT: 1" in stdout
    assert "RETRY: 1" in stdout


def test_command_reports_lost_claim():
    with patch(
        f"{COMMAND_MODULE}.process_next_notification",
        side_effect=[
            NotificationProcessingResult.LOST_CLAIM,
            NotificationProcessingResult.EMPTY,
        ],
    ):
        stdout, stderr = run_command()

    assert "LOST_CLAIM: 1" in stdout
    assert "потеря токена" in stderr


def test_lost_claim_counts_towards_limit():
    with patch(
        f"{COMMAND_MODULE}.process_next_notification",
        return_value=(
            NotificationProcessingResult.LOST_CLAIM
        ),
    ) as mocked_process:
        stdout, _ = run_command(limit=2)

    assert mocked_process.call_count == 2
    assert "LOST_CLAIM: 2" in stdout


def test_empty_result_stops_processing():
    with patch(
        f"{COMMAND_MODULE}.process_next_notification",
        return_value=(
            NotificationProcessingResult.EMPTY
        ),
    ) as mocked_process:
        run_command(limit=100)

    mocked_process.assert_called_once()


def test_command_passes_recovery_limit():
    with patch(
        f"{COMMAND_MODULE}.recover_stale_notifications",
        return_value=NotificationRecoveryResult(),
    ) as mocked_recover:
        run_command(recovery_limit=25)

    mocked_recover.assert_called_once_with(
        limit=25,
    )


def test_dry_run_does_not_send_email(
    create_notification,
    mailoutbox,
):
    create_notification()

    stdout, _ = run_command(dry_run=True)

    assert "DRY-RUN" in stdout
    assert len(mailoutbox) == 0


def test_dry_run_does_not_modify_database(
    create_notification,
    create_stale_notification,
):
    create_notification()
    create_stale_notification()

    before = list(
        EmailNotification.objects
        .order_by("pk")
        .values()
    )

    run_command(dry_run=True)

    after = list(
        EmailNotification.objects
        .order_by("pk")
        .values()
    )

    assert before == after


def test_dry_run_does_not_call_worker():
    with (
        patch(
            f"{COMMAND_MODULE}.process_next_notification",
        ) as mocked_process,
        patch(
            f"{COMMAND_MODULE}.recover_stale_notifications",
        ) as mocked_recover,
    ):
        run_command(dry_run=True)

    mocked_process.assert_not_called()
    mocked_recover.assert_not_called()


def test_dry_run_counts_ready_notifications(
    create_notification,
):
    create_notification()

    create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=1,
    )

    create_notification(
        next_attempt_at=(
            timezone.now()
            + timedelta(hours=1)
        ),
    )

    stdout, _ = run_command(dry_run=True)

    assert "Всего уведомлений: 3" in stdout
    assert "PENDING: 2" in stdout
    assert "RETRY: 1" in stdout
    assert "Готово к отправке: 2" in stdout


def test_dry_run_counts_stale_notifications(
    create_stale_notification,
):
    create_stale_notification()

    create_stale_notification(
        processing_started_at=timezone.now(),
    )

    stdout, _ = run_command(dry_run=True)

    assert "PROCESSING: 2" in stdout
    assert "Зависших уведомлений: 1" in stdout


def test_dry_run_displays_limits():
    stdout, _ = run_command(
        dry_run=True,
        limit=10,
        recovery_limit=20,
    )

    assert "Лимит обработки: 10" in stdout
    assert "Лимит восстановления: 20" in stdout


@pytest.mark.parametrize(
    "limit",
    [0, -1, True, 1.5, "100"],
)
def test_invalid_processing_limit(limit):
    with pytest.raises(CommandError):
        run_command(limit=limit)


@pytest.mark.parametrize(
    "limit",
    [0, -1, True, 1.5, "100"],
)
def test_invalid_recovery_limit(limit):
    with pytest.raises(CommandError):
        run_command(recovery_limit=limit)


@pytest.mark.parametrize(
    "timeout",
    [0, -1, True, "300"],
)
def test_invalid_processing_timeout(
    timeout,
    settings,
):
    settings.EMAIL_NOTIFICATION_PROCESSING_TIMEOUT = (
        timeout
    )

    with pytest.raises(CommandError):
        run_command()


@pytest.mark.parametrize(
    "delays",
    [
        [],
        [0],
        [-60],
        [True],
        ["60"],
        None,
    ],
)
def test_invalid_retry_delays(
    delays,
    settings,
):
    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = (
        delays
    )

    with pytest.raises(CommandError):
        run_command()


def test_invalid_settings_do_not_modify_queue(
    create_notification,
    settings,
):
    notification = create_notification()

    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = []

    with pytest.raises(CommandError):
        run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.PENDING
    )

    assert notification.attempts == 0


def test_command_rejects_open_transaction(
    create_notification,
    mailoutbox,
):
    notification = create_notification()

    with transaction.atomic():
        with pytest.raises(
            CommandError,
            match="внутри транзакции",
        ):
            run_command()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.PENDING
    )

    assert len(mailoutbox) == 0


def test_recovery_database_error():
    with patch(
        f"{COMMAND_MODULE}.recover_stale_notifications",
        side_effect=OperationalError(
            "Database unavailable"
        ),
    ):
        with pytest.raises(
            CommandError,
            match="Ошибка базы данных",
        ):
            run_command()


def test_processing_database_error():
    with patch(
        f"{COMMAND_MODULE}.process_next_notification",
        side_effect=OperationalError(
            "Database unavailable"
        ),
    ):
        with pytest.raises(
            CommandError,
            match="Ошибка базы данных",
        ):
            run_command()


def test_dry_run_database_error():
    with patch(
        f"{COMMAND_MODULE}.EmailNotification.objects.aggregate",
        side_effect=OperationalError(
            "Database unavailable"
        ),
    ):
        with pytest.raises(
            CommandError,
            match="Ошибка базы данных",
        ):
            run_command(dry_run=True)


def test_database_error_does_not_expose_secret(
    caplog,
):
    secret = "secret-database-password"

    with patch(
        f"{COMMAND_MODULE}.process_next_notification",
        side_effect=OperationalError(secret),
    ):
        with pytest.raises(CommandError) as exc_info:
            run_command()

    assert secret not in str(exc_info.value)
    assert secret not in caplog.text


def test_unknown_processing_result_is_rejected():
    with patch(
        f"{COMMAND_MODULE}.process_next_notification",
        return_value="unknown",
    ):
        with pytest.raises(
            CommandError,
            match="неизвестный результат",
        ):
            run_command()


def test_command_reports_execution_time():
    stdout, _ = run_command()

    assert "Время выполнения:" in stdout


def test_repeated_command_does_not_resend_email(
    create_notification,
    mailoutbox,
):
    create_notification()

    run_command()
    run_command()

    assert len(mailoutbox) == 1
