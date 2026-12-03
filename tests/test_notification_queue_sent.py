
import uuid

import pytest

from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.queue import (
    claim_next_notification,
    mark_notification_sent,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def notification():
    return EmailNotification.objects.create(
        ticket_number=1,
        event=EmailNotification.Event.TICKET_CREATED,
        recipient="it@example.com",
        subject="Тестовое уведомление",
        body="Проверка успешной отправки.",
        deduplication_key=(
            f"test:sent:{uuid.uuid4()}"
        ),
    )


@pytest.fixture
def claimed_notification(notification):
    claimed = claim_next_notification()

    assert claimed.pk == notification.pk

    return claimed


def mark_sent(notification):
    return mark_notification_sent(
        notification_id=notification.pk,
        processing_token=(
            notification.processing_token
        ),
    )


def test_processing_notification_can_be_marked_sent(
    claimed_notification,
):
    result = mark_sent(
        claimed_notification
    )

    assert result is True

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.status
        == EmailNotification.Status.SENT
    )


def test_mark_sent_sets_sent_at(
    claimed_notification,
):
    before = timezone.now()

    mark_sent(claimed_notification)

    after = timezone.now()

    claimed_notification.refresh_from_db()

    assert (
        before
        <= claimed_notification.sent_at
        <= after
    )


def test_mark_sent_clears_processing_fields(
    claimed_notification,
):
    mark_sent(claimed_notification)

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.processing_token
        is None
    )

    assert (
        claimed_notification.processing_started_at
        is None
    )

    assert (
        claimed_notification.next_attempt_at
        is None
    )


def test_mark_sent_preserves_attempts(
    claimed_notification,
):
    original_attempts = (
        claimed_notification.attempts
    )

    mark_sent(claimed_notification)

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.attempts
        == original_attempts
    )


def test_mark_sent_clears_previous_error(
    claimed_notification,
):
    EmailNotification.objects.filter(
        pk=claimed_notification.pk,
    ).update(
        last_error="Previous Exchange failure",
    )

    mark_sent(claimed_notification)

    claimed_notification.refresh_from_db()

    assert claimed_notification.last_error == ""


def test_mark_sent_updates_updated_at(
    claimed_notification,
):
    before = timezone.now()

    mark_sent(claimed_notification)

    after = timezone.now()

    claimed_notification.refresh_from_db()

    assert (
        before
        <= claimed_notification.updated_at
        <= after
    )


def test_wrong_processing_token_cannot_mark_sent(
    claimed_notification,
):
    original_token = (
        claimed_notification.processing_token
    )

    result = mark_notification_sent(
        notification_id=claimed_notification.pk,
        processing_token=uuid.uuid4(),
    )

    assert result is False

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.status
        == EmailNotification.Status.PROCESSING
    )

    assert (
        claimed_notification.processing_token
        == original_token
    )

    assert claimed_notification.sent_at is None


def test_missing_processing_token_cannot_mark_sent(
    claimed_notification,
):
    result = mark_notification_sent(
        notification_id=claimed_notification.pk,
        processing_token=None,
    )

    assert result is False

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.status
        == EmailNotification.Status.PROCESSING
    )


def test_pending_notification_cannot_be_marked_sent(
    notification,
):
    result = mark_notification_sent(
        notification_id=notification.pk,
        processing_token=uuid.uuid4(),
    )

    assert result is False

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )

    assert notification.sent_at is None


def test_missing_notification_returns_false(
    claimed_notification,
):
    notification_id = claimed_notification.pk
    token = claimed_notification.processing_token

    claimed_notification.delete()

    result = mark_notification_sent(
        notification_id=notification_id,
        processing_token=token,
    )

    assert result is False


def test_repeated_mark_sent_does_not_change_sent_at(
    claimed_notification,
):
    token = claimed_notification.processing_token

    assert mark_sent(
        claimed_notification
    ) is True

    claimed_notification.refresh_from_db()

    original_sent_at = (
        claimed_notification.sent_at
    )

    result = mark_notification_sent(
        notification_id=claimed_notification.pk,
        processing_token=token,
    )

    assert result is False

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.sent_at
        == original_sent_at
    )


def test_sent_notification_cannot_be_claimed_again(
    claimed_notification,
):
    assert mark_sent(
        claimed_notification
    ) is True

    assert claim_next_notification() is None


def test_mark_sent_preserves_email_content(
    claimed_notification,
):
    original = (
        claimed_notification.recipient,
        claimed_notification.subject,
        claimed_notification.body,
        claimed_notification.deduplication_key,
    )

    mark_sent(claimed_notification)

    claimed_notification.refresh_from_db()

    assert (
        claimed_notification.recipient,
        claimed_notification.subject,
        claimed_notification.body,
        claimed_notification.deduplication_key,
    ) == original


def test_sent_notification_is_terminal(
    claimed_notification,
):
    mark_sent(claimed_notification)

    claimed_notification.refresh_from_db()

    assert claimed_notification.is_terminal is True
