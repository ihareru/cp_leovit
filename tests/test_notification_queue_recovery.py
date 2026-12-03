
import uuid

from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta

import pytest

from django.db import (
    close_old_connections,
    connections,
    transaction,
)
from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.queue import (
    NotificationRecoveryResult,
    claim_next_notification,
    mark_notification_failed,
    mark_notification_sent,
    recover_stale_notifications,
)


pytestmark = pytest.mark.django_db


@pytest.fixture(autouse=True)
def recovery_settings(settings):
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
            "subject": "Проверка восстановления",
            "body": "Тест зависшего уведомления.",
            "deduplication_key": (
                f"test:recovery:{uuid.uuid4()}"
            ),
            "status": EmailNotification.Status.PROCESSING,
            "attempts": 1,
            "max_attempts": 5,
            "next_attempt_at": None,
            "processing_started_at": (
                timezone.now()
                - timedelta(seconds=600)
            ),
            "processing_token": uuid.uuid4(),
        }

        data.update(overrides)

        return EmailNotification.objects.create(
            **data
        )

    return factory


@pytest.fixture
def stale_notification(create_notification):
    return create_notification()


def test_empty_queue_returns_zero_statistics():
    result = recover_stale_notifications()

    assert result == NotificationRecoveryResult(
        recovered=0,
        retry=0,
        failed=0,
    )


def test_stale_notification_is_recovered(
    stale_notification,
):
    result = recover_stale_notifications()

    assert result.recovered == 1
    assert result.retry == 1
    assert result.failed == 0

    stale_notification.refresh_from_db()

    assert (
        stale_notification.status
        == EmailNotification.Status.RETRY
    )


def test_recent_processing_is_not_recovered(
    create_notification,
):
    notification = create_notification(
        processing_started_at=(
            timezone.now()
            - timedelta(seconds=60)
        ),
    )

    result = recover_stale_notifications()

    assert result.recovered == 0

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PROCESSING
    )


def test_notification_at_timeout_boundary_is_recovered(
    create_notification,
):
    notification = create_notification(
        processing_started_at=(
            timezone.now()
            - timedelta(seconds=300)
        ),
    )

    result = recover_stale_notifications()

    assert result.recovered == 1

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.RETRY
    )


def test_recovery_uses_configured_timeout(
    create_notification,
    settings,
):
    settings.EMAIL_NOTIFICATION_PROCESSING_TIMEOUT = 900

    notification = create_notification(
        processing_started_at=(
            timezone.now()
            - timedelta(seconds=600)
        ),
    )

    result = recover_stale_notifications()

    assert result.recovered == 0

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PROCESSING
    )


def test_recovery_preserves_attempt_count(
    stale_notification,
):
    original_attempts = stale_notification.attempts

    recover_stale_notifications()

    stale_notification.refresh_from_db()

    assert (
        stale_notification.attempts
        == original_attempts
    )


def test_recovery_clears_processing_fields(
    stale_notification,
):
    recover_stale_notifications()

    stale_notification.refresh_from_db()

    assert stale_notification.processing_token is None

    assert (
        stale_notification.processing_started_at
        is None
    )

    assert stale_notification.sent_at is None


def test_recovery_saves_error(stale_notification):
    recover_stale_notifications()

    stale_notification.refresh_from_db()

    assert (
        "Превышено время обработки"
        in stale_notification.last_error
    )

    assert "300" in stale_notification.last_error

    assert (
        "Результат предыдущей отправки неизвестен"
        in stale_notification.last_error
    )


def test_recovery_replaces_previous_error(
    stale_notification,
):
    EmailNotification.objects.filter(
        pk=stale_notification.pk,
    ).update(
        last_error="Previous Exchange error",
    )

    recover_stale_notifications()

    stale_notification.refresh_from_db()

    assert (
        "Previous Exchange error"
        not in stale_notification.last_error
    )


@pytest.mark.parametrize(
    ("attempts", "delay"),
    [
        (1, 60),
        (2, 300),
        (3, 900),
        (4, 3600),
    ],
)
def test_recovery_uses_retry_schedule(
    create_notification,
    attempts,
    delay,
):
    notification = create_notification(
        attempts=attempts,
    )

    before = timezone.now()

    recover_stale_notifications()

    after = timezone.now()

    notification.refresh_from_db()

    assert (
        before + timedelta(seconds=delay)
        <= notification.next_attempt_at
        <= after + timedelta(seconds=delay)
    )


def test_exhausted_notification_becomes_failed(
    create_notification,
):
    notification = create_notification(
        attempts=5,
        max_attempts=5,
    )

    result = recover_stale_notifications()

    assert result.recovered == 1
    assert result.retry == 0
    assert result.failed == 1

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.FAILED
    )

    assert notification.attempts == 5
    assert notification.next_attempt_at is None
    assert notification.processing_token is None
    assert notification.processing_started_at is None
    assert notification.sent_at is None
    assert notification.is_terminal is True


def test_recovery_uses_notification_attempt_limit(
    create_notification,
):
    notification = create_notification(
        attempts=2,
        max_attempts=2,
    )

    result = recover_stale_notifications()

    assert result.failed == 1

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.FAILED
    )


def test_recovery_returns_combined_statistics(
    create_notification,
):
    create_notification(attempts=1)
    create_notification(attempts=3)
    create_notification(attempts=5)

    result = recover_stale_notifications()

    assert result == NotificationRecoveryResult(
        recovered=3,
        retry=2,
        failed=1,
    )


def test_recovery_respects_limit(
    create_notification,
):
    for _ in range(5):
        create_notification()

    result = recover_stale_notifications(
        limit=2,
    )

    assert result.recovered == 2

    assert EmailNotification.objects.filter(
        status=EmailNotification.Status.PROCESSING,
    ).count() == 3


def test_oldest_notification_is_recovered_first(
    create_notification,
):
    now = timezone.now()

    newer = create_notification(
        processing_started_at=(
            now - timedelta(seconds=400)
        ),
    )

    older = create_notification(
        processing_started_at=(
            now - timedelta(seconds=900)
        ),
    )

    recover_stale_notifications(limit=1)

    older.refresh_from_db()
    newer.refresh_from_db()

    assert older.status == EmailNotification.Status.RETRY

    assert (
        newer.status
        == EmailNotification.Status.PROCESSING
    )


def test_same_start_time_uses_primary_key_order(
    create_notification,
):
    started_at = (
        timezone.now()
        - timedelta(seconds=600)
    )

    first = create_notification(
        processing_started_at=started_at,
    )

    second = create_notification(
        processing_started_at=started_at,
    )

    recover_stale_notifications(limit=1)

    first.refresh_from_db()
    second.refresh_from_db()

    assert first.status == EmailNotification.Status.RETRY

    assert (
        second.status
        == EmailNotification.Status.PROCESSING
    )


def test_repeated_recovery_does_not_change_record(
    stale_notification,
):
    first = recover_stale_notifications()

    stale_notification.refresh_from_db()

    original_schedule = (
        stale_notification.next_attempt_at
    )

    second = recover_stale_notifications()

    stale_notification.refresh_from_db()

    assert first.recovered == 1
    assert second.recovered == 0

    assert (
        stale_notification.next_attempt_at
        == original_schedule
    )


@pytest.mark.parametrize(
    "status",
    [
        EmailNotification.Status.PENDING,
        EmailNotification.Status.RETRY,
        EmailNotification.Status.SENT,
        EmailNotification.Status.FAILED,
        EmailNotification.Status.SKIPPED,
    ],
)
def test_non_processing_status_is_not_recovered(
    create_notification,
    status,
):
    overrides = {
        "status": status,
        "processing_token": None,
        "processing_started_at": None,
        "next_attempt_at": None,
    }

    if status in (
        EmailNotification.Status.PENDING,
        EmailNotification.Status.RETRY,
    ):
        overrides["next_attempt_at"] = timezone.now()

    if status == EmailNotification.Status.SENT:
        overrides["sent_at"] = timezone.now()

    if status == EmailNotification.Status.SKIPPED:
        overrides["attempts"] = 0
        overrides["recipient"] = ""
        overrides["last_error"] = "Recipient not specified"

    notification = create_notification(
        **overrides
    )

    result = recover_stale_notifications()

    assert result.recovered == 0

    notification.refresh_from_db()

    assert notification.status == status


def test_old_token_cannot_mark_recovered_as_sent(
    stale_notification,
):
    old_token = stale_notification.processing_token

    recover_stale_notifications()

    result = mark_notification_sent(
        notification_id=stale_notification.pk,
        processing_token=old_token,
    )

    assert result is False

    stale_notification.refresh_from_db()

    assert (
        stale_notification.status
        == EmailNotification.Status.RETRY
    )


def test_old_token_cannot_register_failure(
    stale_notification,
):
    old_token = stale_notification.processing_token

    recover_stale_notifications()

    stale_notification.refresh_from_db()

    original_error = stale_notification.last_error

    result = mark_notification_failed(
        notification_id=stale_notification.pk,
        processing_token=old_token,
        error="Late worker error",
    )

    assert result is None

    stale_notification.refresh_from_db()

    assert (
        stale_notification.last_error
        == original_error
    )


def test_recovered_notification_waits_for_schedule(
    stale_notification,
):
    recover_stale_notifications()

    assert claim_next_notification() is None


def test_recovered_notification_can_be_claimed_again(
    stale_notification,
):
    old_token = stale_notification.processing_token

    recover_stale_notifications()

    EmailNotification.objects.filter(
        pk=stale_notification.pk,
    ).update(
        next_attempt_at=(
            timezone.now()
            - timedelta(seconds=1)
        ),
    )

    claimed = claim_next_notification()

    assert claimed.pk == stale_notification.pk
    assert claimed.attempts == 2
    assert claimed.processing_token != old_token

    assert (
        claimed.status
        == EmailNotification.Status.PROCESSING
    )


def test_old_token_cannot_modify_new_claim(
    stale_notification,
):
    old_token = stale_notification.processing_token

    recover_stale_notifications()

    EmailNotification.objects.filter(
        pk=stale_notification.pk,
    ).update(
        next_attempt_at=(
            timezone.now()
            - timedelta(seconds=1)
        ),
    )

    claimed = claim_next_notification()

    assert mark_notification_sent(
        notification_id=claimed.pk,
        processing_token=old_token,
    ) is False

    assert mark_notification_failed(
        notification_id=claimed.pk,
        processing_token=old_token,
        error="Late error",
    ) is None

    claimed.refresh_from_db()

    assert (
        claimed.status
        == EmailNotification.Status.PROCESSING
    )

    assert claimed.processing_token != old_token
    assert claimed.attempts == 2


def test_recovery_preserves_email_content(
    stale_notification,
):
    original = (
        stale_notification.recipient,
        stale_notification.subject,
        stale_notification.body,
        stale_notification.deduplication_key,
    )

    recover_stale_notifications()

    stale_notification.refresh_from_db()

    assert (
        stale_notification.recipient,
        stale_notification.subject,
        stale_notification.body,
        stale_notification.deduplication_key,
    ) == original


def test_recovery_updates_updated_at(
    stale_notification,
):
    before = timezone.now()

    recover_stale_notifications()

    after = timezone.now()

    stale_notification.refresh_from_db()

    assert (
        before
        <= stale_notification.updated_at
        <= after
    )


def test_recovery_does_not_send_email(
    stale_notification,
    mailoutbox,
):
    recover_stale_notifications()

    assert len(mailoutbox) == 0


@pytest.mark.parametrize(
    "limit",
    [0, -1, True, 1.5, "100"],
)
def test_invalid_recovery_limit(limit):
    with pytest.raises(ValueError):
        recover_stale_notifications(
            limit=limit,
        )


@pytest.mark.parametrize(
    "timeout",
    [0, -1, True, 1.5, "300"],
)
def test_invalid_processing_timeout(
    timeout,
    settings,
):
    settings.EMAIL_NOTIFICATION_PROCESSING_TIMEOUT = (
        timeout
    )

    with pytest.raises(ValueError):
        recover_stale_notifications()


def test_recovery_rollback_restores_notification(
    stale_notification,
):
    original_token = (
        stale_notification.processing_token
    )

    with pytest.raises(RuntimeError):
        with transaction.atomic():
            result = recover_stale_notifications()

            assert result.recovered == 1

            raise RuntimeError(
                "Rollback recovery"
            )

    stale_notification.refresh_from_db()

    assert (
        stale_notification.status
        == EmailNotification.Status.PROCESSING
    )

    assert (
        stale_notification.processing_token
        == original_token
    )

    assert stale_notification.next_attempt_at is None


def recover_in_separate_connection():
    close_old_connections()

    try:
        with connections["default"].cursor() as cursor:
            cursor.execute(
                "SET lock_timeout = '2s'"
            )

            cursor.execute(
                "SET statement_timeout = '5s'"
            )

        return recover_stale_notifications()

    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_locked_notification_is_skipped(
    create_notification,
):
    first = create_notification(
        processing_started_at=(
            timezone.now()
            - timedelta(seconds=900)
        ),
    )

    second = create_notification(
        processing_started_at=(
            timezone.now()
            - timedelta(seconds=600)
        ),
    )

    with ThreadPoolExecutor(
        max_workers=1,
    ) as pool:
        with transaction.atomic():
            EmailNotification.objects.select_for_update().get(
                pk=first.pk,
            )

            future = pool.submit(
                recover_in_separate_connection
            )

            result = future.result(timeout=10)

            assert result.recovered == 1

    first.refresh_from_db()
    second.refresh_from_db()

    assert (
        first.status
        == EmailNotification.Status.PROCESSING
    )

    assert (
        second.status
        == EmailNotification.Status.RETRY
    )


@pytest.mark.django_db(transaction=True)
def test_parallel_recovery_does_not_duplicate_processing(
    stale_notification,
):
    with ThreadPoolExecutor(
        max_workers=2,
    ) as pool:
        futures = [
            pool.submit(
                recover_in_separate_connection
            )
            for _ in range(2)
        ]

        results = [
            future.result(timeout=10)
            for future in futures
        ]

    assert sum(
        result.recovered
        for result in results
    ) == 1

    assert sum(
        result.retry
        for result in results
    ) == 1

    assert sum(
        result.failed
        for result in results
    ) == 0

    stale_notification.refresh_from_db()

    assert (
        stale_notification.status
        == EmailNotification.Status.RETRY
    )

    assert stale_notification.attempts == 1
    assert stale_notification.processing_token is None
