
import uuid

from datetime import timedelta

import pytest

from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.queue import (
    claim_next_notification,
    get_notification_retry_delay,
    mark_notification_failed,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def create_notification():
    def factory(**overrides):
        data = {
            "ticket_number": 1,
            "event": (
                EmailNotification.Event.TICKET_CREATED
            ),
            "recipient": "it@example.com",
            "subject": "Проверка повторной отправки",
            "body": "Тест очереди уведомлений.",
            "deduplication_key": (
                f"test:retry:{uuid.uuid4()}"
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
def claimed_notification(create_notification):
    notification = create_notification()

    claimed = claim_next_notification()

    assert claimed.pk == notification.pk

    return claimed


def mark_failed(
    notification,
    error="Exchange unavailable",
):
    return mark_notification_failed(
        notification_id=notification.pk,
        processing_token=(
            notification.processing_token
        ),
        error=error,
    )


@pytest.mark.parametrize(
    ("attempts", "expected_delay"),
    [
        (1, 60),
        (2, 300),
        (3, 900),
        (4, 3600),
        (5, 3600),
        (10, 3600),
    ],
)
def test_retry_delay(
    attempts,
    expected_delay,
    settings,
):
    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = [
        60,
        300,
        900,
        3600,
    ]

    assert (
        get_notification_retry_delay(attempts)
        == expected_delay
    )


def test_retry_delay_uses_settings(settings):
    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = [
        10,
        20,
        30,
    ]

    assert get_notification_retry_delay(2) == 20


def test_zero_attempts_is_invalid():
    with pytest.raises(ValueError):
        get_notification_retry_delay(0)


def test_empty_retry_delays_are_invalid(settings):
    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = []

    with pytest.raises(ValueError):
        get_notification_retry_delay(1)


@pytest.mark.parametrize(
    "delays",
    [
        [0],
        [-60],
        [True],
        ["60"],
    ],
)
def test_invalid_retry_delays(
    delays,
    settings,
):
    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = delays

    with pytest.raises(ValueError):
        get_notification_retry_delay(1)


def test_first_failure_schedules_retry(
    claimed_notification,
):
    result = mark_failed(claimed_notification)

    assert result == EmailNotification.Status.RETRY

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.status
        == EmailNotification.Status.RETRY
    )


def test_retry_schedule_is_correct(
    claimed_notification,
    settings,
):
    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = [
        60,
        300,
        900,
        3600,
    ]

    before = timezone.now()

    mark_failed(claimed_notification)

    after = timezone.now()

    claimed_notification.refresh_from_db()

    assert (
        before + timedelta(seconds=60)
        <= claimed_notification.next_attempt_at
        <= after + timedelta(seconds=60)
    )


def test_failure_preserves_attempt_count(
    claimed_notification,
):
    mark_failed(claimed_notification)

    claimed_notification.refresh_from_db()

    assert claimed_notification.attempts == 1


def test_failure_clears_processing_fields(
    claimed_notification,
):
    mark_failed(claimed_notification)

    claimed_notification.refresh_from_db()

    assert claimed_notification.processing_token is None

    assert (
        claimed_notification.processing_started_at
        is None
    )

    assert claimed_notification.sent_at is None


def test_failure_saves_error(
    claimed_notification,
):
    mark_failed(
        claimed_notification,
        error="ActiveSync HTTP error: 403",
    )

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.last_error
        == "ActiveSync HTTP error: 403"
    )


def test_failure_replaces_previous_error(
    claimed_notification,
):
    EmailNotification.objects.filter(
        pk=claimed_notification.pk,
    ).update(
        last_error="Previous error",
    )

    mark_failed(
        claimed_notification,
        error="New error",
    )

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.last_error
        == "New error"
    )


def test_empty_error_gets_default_message(
    claimed_notification,
):
    mark_failed(
        claimed_notification,
        error="   ",
    )

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.last_error
        == "Неизвестная ошибка отправки."
    )


def test_error_length_is_limited(
    claimed_notification,
):
    mark_failed(
        claimed_notification,
        error="X" * 2000,
    )

    claimed_notification.refresh_from_db()

    assert len(claimed_notification.last_error) == 1000


def test_final_attempt_marks_notification_failed(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=4,
        max_attempts=5,
    )

    claimed = claim_next_notification()

    result = mark_failed(claimed)

    assert result == EmailNotification.Status.FAILED

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.FAILED
    )

    assert notification.attempts == 5
    assert notification.next_attempt_at is None
    assert notification.processing_token is None
    assert notification.processing_started_at is None
    assert notification.is_terminal is True


def test_notification_uses_its_own_attempt_limit(
    create_notification,
    settings,
):
    settings.EMAIL_NOTIFICATION_MAX_ATTEMPTS = 10

    notification = create_notification(
        max_attempts=1,
    )

    claimed = claim_next_notification()

    assert mark_failed(claimed) == (
        EmailNotification.Status.FAILED
    )

    notification.refresh_from_db()

    assert notification.attempts == 1


def test_wrong_token_cannot_register_failure(
    claimed_notification,
):
    result = mark_notification_failed(
        notification_id=claimed_notification.pk,
        processing_token=uuid.uuid4(),
        error="Wrong token",
    )

    assert result is None

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.status
        == EmailNotification.Status.PROCESSING
    )

    assert claimed_notification.last_error == ""


def test_missing_token_cannot_register_failure(
    claimed_notification,
):
    result = mark_notification_failed(
        notification_id=claimed_notification.pk,
        processing_token=None,
        error="Missing token",
    )

    assert result is None


def test_pending_notification_cannot_register_failure(
    create_notification,
):
    notification = create_notification()

    result = mark_notification_failed(
        notification_id=notification.pk,
        processing_token=uuid.uuid4(),
        error="Invalid status",
    )

    assert result is None

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )


def test_missing_notification_returns_none(
    claimed_notification,
):
    notification_id = claimed_notification.pk
    token = claimed_notification.processing_token

    claimed_notification.delete()

    result = mark_notification_failed(
        notification_id=notification_id,
        processing_token=token,
        error="Missing notification",
    )

    assert result is None


def test_repeated_failure_registration_is_ignored(
    claimed_notification,
):
    assert mark_failed(claimed_notification) == (
        EmailNotification.Status.RETRY
    )

    assert mark_failed(claimed_notification) is None


def test_retry_cannot_be_claimed_before_schedule(
    claimed_notification,
):
    mark_failed(claimed_notification)

    assert claim_next_notification() is None


def test_due_retry_can_be_claimed_again(
    claimed_notification,
):
    old_token = claimed_notification.processing_token

    mark_failed(claimed_notification)

    EmailNotification.objects.filter(
        pk=claimed_notification.pk,
    ).update(
        next_attempt_at=(
            timezone.now()
            - timedelta(seconds=1)
        ),
    )

    claimed = claim_next_notification()

    assert claimed.pk == claimed_notification.pk
    assert claimed.attempts == 2

    assert claimed.processing_token != old_token

    assert (
        claimed.status
        == EmailNotification.Status.PROCESSING
    )


def test_failed_notification_cannot_be_claimed(
    create_notification,
):
    create_notification(max_attempts=1)

    claimed = claim_next_notification()

    assert mark_failed(claimed) == (
        EmailNotification.Status.FAILED
    )

    assert claim_next_notification() is None


def test_failure_preserves_email_content(
    claimed_notification,
):
    original = (
        claimed_notification.recipient,
        claimed_notification.subject,
        claimed_notification.body,
        claimed_notification.deduplication_key,
    )

    mark_failed(claimed_notification)

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.recipient,
        claimed_notification.subject,
        claimed_notification.body,
        claimed_notification.deduplication_key,
    ) == original


def test_failure_updates_updated_at(
    claimed_notification,
):
    before = timezone.now()

    mark_failed(claimed_notification)

    after = timezone.now()

    claimed_notification.refresh_from_db()

    assert (
        before
        <= claimed_notification.updated_at
        <= after
    )
