
import uuid

from datetime import timedelta
from unittest.mock import patch

import pytest

from django.db import OperationalError, transaction
from django.utils import timezone

from apps.notifications.backends.activesync import (
    ActiveSyncError,
)
from apps.notifications.delivery import (
    NotificationDeliveryError,
)
from apps.notifications.models import EmailNotification
from apps.notifications.worker import (
    NotificationProcessingResult,
    get_safe_delivery_error,
    process_next_notification,
)


pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def create_notification():
    def factory(**overrides):
        data = {
            "ticket_number": 1,
            "event": (
                EmailNotification.Event.TICKET_CREATED
            ),
            "recipient": "it@example.com",
            "subject": "Проверка обработчика",
            "body": "Тест фоновой отправки.",
            "deduplication_key": (
                f"test:worker:{uuid.uuid4()}"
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
def notification(create_notification):
    return create_notification()


def test_empty_queue():
    assert process_next_notification() == (
        NotificationProcessingResult.EMPTY
    )


def test_worker_sends_notification(
    notification,
    mailoutbox,
):
    result = process_next_notification()

    assert result == NotificationProcessingResult.SENT
    assert len(mailoutbox) == 1

    assert mailoutbox[0].to == [
        notification.recipient
    ]

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.SENT
    )

    assert notification.attempts == 1
    assert notification.sent_at is not None


def test_worker_clears_processing_fields(
    notification,
):
    process_next_notification()

    notification.refresh_from_db()

    assert notification.processing_token is None
    assert notification.processing_started_at is None
    assert notification.next_attempt_at is None


def test_worker_handles_activesync_failure(
    notification,
):
    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=ActiveSyncError(
            "ActiveSync HTTP error: 403"
        ),
    ):
        result = process_next_notification()

    assert result == NotificationProcessingResult.RETRY

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.RETRY
    )

    assert notification.attempts == 1
    assert notification.next_attempt_at is not None

    assert (
        notification.last_error
        == "ActiveSync HTTP error: 403"
    )


def test_worker_handles_network_failure(
    notification,
):
    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=OSError(
            "Connection unavailable"
        ),
    ):
        result = process_next_notification()

    assert result == NotificationProcessingResult.RETRY

    notification.refresh_from_db()

    assert (
        notification.last_error
        == "Ошибка соединения с почтовым сервером."
    )


def test_worker_handles_timeout(notification):
    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=TimeoutError(),
    ):
        result = process_next_notification()

    assert result == NotificationProcessingResult.RETRY

    notification.refresh_from_db()

    assert (
        notification.last_error
        == "Превышено время ожидания почтового сервера."
    )


def test_worker_handles_unconfirmed_delivery(
    notification,
):
    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=NotificationDeliveryError(
            "Delivery not confirmed"
        ),
    ):
        result = process_next_notification()

    assert result == NotificationProcessingResult.RETRY

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.RETRY
    )


def test_worker_handles_unexpected_exception(
    notification,
):
    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=RuntimeError(
            "Unexpected failure"
        ),
    ):
        result = process_next_notification()

    assert result == NotificationProcessingResult.RETRY

    notification.refresh_from_db()

    assert (
        notification.last_error
        == "Непредвиденная ошибка отправки: RuntimeError."
    )


def test_worker_marks_final_failure(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=4,
        max_attempts=5,
    )

    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=OSError(),
    ):
        result = process_next_notification()

    assert result == NotificationProcessingResult.FAILED

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.FAILED
    )

    assert notification.attempts == 5
    assert notification.next_attempt_at is None


def test_worker_does_not_retry_immediately(
    notification,
):
    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=OSError(),
    ) as mocked_send:
        first = process_next_notification()
        second = process_next_notification()

    assert first == NotificationProcessingResult.RETRY
    assert second == NotificationProcessingResult.EMPTY

    mocked_send.assert_called_once()


def test_worker_succeeds_after_previous_failure(
    notification,
    mailoutbox,
):
    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=OSError(),
    ):
        assert process_next_notification() == (
            NotificationProcessingResult.RETRY
        )

    EmailNotification.objects.filter(
        pk=notification.pk,
    ).update(
        next_attempt_at=(
            timezone.now()
            - timedelta(seconds=1)
        ),
    )

    assert process_next_notification() == (
        NotificationProcessingResult.SENT
    )

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.SENT
    )

    assert notification.attempts == 2
    assert notification.last_error == ""
    assert len(mailoutbox) == 1


def test_worker_does_not_resend_sent_notification(
    notification,
    mailoutbox,
):
    assert process_next_notification() == (
        NotificationProcessingResult.SENT
    )

    assert process_next_notification() == (
        NotificationProcessingResult.EMPTY
    )

    assert len(mailoutbox) == 1


def test_worker_processes_one_notification_at_a_time(
    create_notification,
    mailoutbox,
):
    first = create_notification()
    second = create_notification()

    assert process_next_notification() == (
        NotificationProcessingResult.SENT
    )

    first.refresh_from_db()
    second.refresh_from_db()

    assert first.status == EmailNotification.Status.SENT

    assert (
        second.status
        == EmailNotification.Status.PENDING
    )

    assert len(mailoutbox) == 1


def test_worker_detects_lost_claim_after_send(
    notification,
):
    with patch(
        "apps.notifications.worker.mark_notification_sent",
        return_value=False,
    ):
        result = process_next_notification()

    assert result == (
        NotificationProcessingResult.LOST_CLAIM
    )


def test_worker_detects_lost_claim_after_failure(
    notification,
):
    with (
        patch(
            "apps.notifications.worker.send_notification",
            side_effect=OSError(),
        ),
        patch(
            "apps.notifications.worker.mark_notification_failed",
            return_value=None,
        ),
    ):
        result = process_next_notification()

    assert result == (
        NotificationProcessingResult.LOST_CLAIM
    )


def test_worker_forbids_open_transaction(
    notification,
    mailoutbox,
):
    with transaction.atomic():
        with pytest.raises(
            RuntimeError,
            match="внутри транзакции",
        ):
            process_next_notification()

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )

    assert notification.attempts == 0
    assert len(mailoutbox) == 0


def test_worker_propagates_claim_database_error():
    with patch(
        "apps.notifications.worker.claim_next_notification",
        side_effect=OperationalError(
            "Database unavailable"
        ),
    ):
        with pytest.raises(OperationalError):
            process_next_notification()


def test_worker_propagates_sent_database_error(
    notification,
    mailoutbox,
):
    with patch(
        "apps.notifications.worker.mark_notification_sent",
        side_effect=OperationalError(
            "Database unavailable"
        ),
    ):
        with pytest.raises(OperationalError):
            process_next_notification()

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PROCESSING
    )

    assert len(mailoutbox) == 1


def test_worker_propagates_failure_database_error(
    notification,
):
    with (
        patch(
            "apps.notifications.worker.send_notification",
            side_effect=OSError(),
        ),
        patch(
            "apps.notifications.worker.mark_notification_failed",
            side_effect=OperationalError(
                "Database unavailable"
            ),
        ),
    ):
        with pytest.raises(OperationalError):
            process_next_notification()

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PROCESSING
    )


def test_worker_does_not_save_sensitive_exception(
    notification,
    caplog,
):
    secret = "secret-test-password-123"

    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=RuntimeError(secret),
    ):
        process_next_notification()

    notification.refresh_from_db()

    assert secret not in notification.last_error
    assert secret not in caplog.text


@pytest.mark.parametrize(
    "status_code",
    [
        401,
        403,
        429,
        500,
        503,
    ],
)
def test_safe_error_preserves_http_status(
    status_code,
):
    error = ActiveSyncError(
        f"ActiveSync HTTP error: {status_code}"
    )

    assert get_safe_delivery_error(error) == (
        f"ActiveSync HTTP error: {status_code}"
    )


def test_safe_error_hides_arbitrary_activesync_message():
    secret = "secret-password"

    error = ActiveSyncError(
        f"Authentication failed: {secret}"
    )

    result = get_safe_delivery_error(error)

    assert secret not in result

    assert result == (
        "Ошибка отправки через ActiveSync."
    )


def test_safe_error_rejects_modified_http_message():
    error = ActiveSyncError(
        "ActiveSync HTTP error: 403 secret-password"
    )

    assert get_safe_delivery_error(error) == (
        "Ошибка отправки через ActiveSync."
    )
