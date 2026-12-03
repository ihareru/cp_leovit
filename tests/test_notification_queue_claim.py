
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
from apps.notifications.queue import claim_next_notification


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
            "subject": "Тестовое уведомление",
            "body": "Проверка обработки очереди.",
            "deduplication_key": (
                f"test:queue:{uuid.uuid4()}"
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


def test_empty_queue_returns_none():
    assert claim_next_notification() is None


def test_pending_notification_is_claimed(
    create_notification,
):
    notification = create_notification()

    claimed = claim_next_notification()

    assert claimed is not None
    assert claimed.pk == notification.pk

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PROCESSING
    )


def test_claim_increments_attempts(
    create_notification,
):
    notification = create_notification()

    claim_next_notification()

    notification.refresh_from_db()

    assert notification.attempts == 1


def test_claim_sets_processing_token(
    create_notification,
):
    notification = create_notification()

    claim_next_notification()

    notification.refresh_from_db()

    assert isinstance(
        notification.processing_token,
        uuid.UUID,
    )


def test_claim_sets_processing_started_at(
    create_notification,
):
    notification = create_notification()

    before = timezone.now()

    claim_next_notification()

    after = timezone.now()

    notification.refresh_from_db()

    assert (
        before
        <= notification.processing_started_at
        <= after
    )


def test_claim_clears_next_attempt_at(
    create_notification,
):
    notification = create_notification()

    claim_next_notification()

    notification.refresh_from_db()

    assert notification.next_attempt_at is None


def test_future_notification_is_not_claimed(
    create_notification,
):
    notification = create_notification(
        next_attempt_at=(
            timezone.now()
            + timedelta(minutes=10)
        ),
    )

    assert claim_next_notification() is None

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )
    assert notification.attempts == 0


def test_due_retry_notification_is_claimed(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=2,
        next_attempt_at=(
            timezone.now()
            - timedelta(minutes=1)
        ),
        last_error="Previous failure",
    )

    claimed = claim_next_notification()

    assert claimed.pk == notification.pk

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PROCESSING
    )
    assert notification.attempts == 3


def test_future_retry_notification_is_not_claimed(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=1,
        next_attempt_at=(
            timezone.now()
            + timedelta(minutes=5)
        ),
    )

    assert claim_next_notification() is None

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.RETRY
    )
    assert notification.attempts == 1


def test_processing_notification_is_not_claimed(
    create_notification,
):
    token = uuid.uuid4()

    notification = create_notification(
        status=EmailNotification.Status.PROCESSING,
        attempts=1,
        processing_started_at=timezone.now(),
        processing_token=token,
        next_attempt_at=None,
    )

    assert claim_next_notification() is None

    notification.refresh_from_db()

    assert notification.processing_token == token
    assert notification.attempts == 1


def test_sent_notification_is_not_claimed(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.SENT,
        attempts=1,
        sent_at=timezone.now(),
        next_attempt_at=None,
    )

    assert claim_next_notification() is None

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.SENT
    )


def test_failed_notification_is_not_claimed(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.FAILED,
        attempts=5,
        next_attempt_at=None,
        last_error="Maximum attempts reached",
    )

    assert claim_next_notification() is None

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.FAILED
    )
    assert notification.attempts == 5


def test_skipped_notification_is_not_claimed(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.SKIPPED,
        recipient="",
        attempts=0,
        next_attempt_at=None,
        last_error="Email is missing",
    )

    assert claim_next_notification() is None

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.SKIPPED
    )
    assert notification.attempts == 0


def test_oldest_due_notification_is_claimed_first(
    create_notification,
):
    now = timezone.now()

    newer = create_notification(
        next_attempt_at=(
            now - timedelta(minutes=1)
        ),
    )

    older = create_notification(
        next_attempt_at=(
            now - timedelta(minutes=10)
        ),
    )

    claimed = claim_next_notification()

    assert claimed.pk == older.pk

    newer.refresh_from_db()

    assert (
        newer.status
        == EmailNotification.Status.PENDING
    )


def test_same_schedule_uses_primary_key_order(
    create_notification,
):
    scheduled_at = (
        timezone.now()
        - timedelta(minutes=1)
    )

    first = create_notification(
        next_attempt_at=scheduled_at,
    )

    second = create_notification(
        next_attempt_at=scheduled_at,
    )

    claimed = claim_next_notification()

    assert first.pk < second.pk
    assert claimed.pk == first.pk


def test_notification_cannot_be_claimed_twice(
    create_notification,
):
    notification = create_notification()

    first = claim_next_notification()
    second = claim_next_notification()

    assert first.pk == notification.pk
    assert second is None

    notification.refresh_from_db()

    assert notification.attempts == 1


def test_multiple_notifications_are_claimed_separately(
    create_notification,
):
    first = create_notification()
    second = create_notification()

    claimed_first = claim_next_notification()
    claimed_second = claim_next_notification()

    assert claimed_first.pk == first.pk
    assert claimed_second.pk == second.pk

    assert claim_next_notification() is None


def test_processing_tokens_are_unique(
    create_notification,
):
    create_notification()
    create_notification()

    first = claim_next_notification()
    second = claim_next_notification()

    assert first.processing_token is not None
    assert second.processing_token is not None

    assert (
        first.processing_token
        != second.processing_token
    )


def test_last_available_attempt_can_be_claimed(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=4,
        max_attempts=5,
    )

    claimed = claim_next_notification()

    assert claimed.pk == notification.pk
    assert claimed.attempts == 5

    assert (
        claimed.status
        == EmailNotification.Status.PROCESSING
    )

    assert claim_next_notification() is None


def test_claim_preserves_previous_error(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=1,
        last_error="Exchange unavailable",
    )

    claim_next_notification()

    notification.refresh_from_db()

    assert (
        notification.last_error
        == "Exchange unavailable"
    )


def test_claim_preserves_email_content(
    create_notification,
):
    notification = create_notification()

    original = (
        notification.recipient,
        notification.subject,
        notification.body,
        notification.deduplication_key,
    )

    claim_next_notification()

    notification.refresh_from_db()

    assert (
        notification.recipient,
        notification.subject,
        notification.body,
        notification.deduplication_key,
    ) == original


def test_claim_does_not_send_email(
    create_notification,
    mailoutbox,
):
    create_notification()

    claim_next_notification()

    assert len(mailoutbox) == 0


def test_claim_rollback_restores_notification(
    create_notification,
):
    notification = create_notification()

    original_schedule = (
        notification.next_attempt_at
    )

    with pytest.raises(RuntimeError):
        with transaction.atomic():
            claimed = claim_next_notification()

            assert (
                claimed.status
                == EmailNotification.Status.PROCESSING
            )

            raise RuntimeError("Rollback test")

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )
    assert notification.attempts == 0
    assert notification.processing_token is None
    assert notification.processing_started_at is None

    assert (
        notification.next_attempt_at
        == original_schedule
    )


def claim_in_separate_connection():
    """
    Выполняет захват уведомления в отдельном потоке
    с независимым соединением PostgreSQL.
    """
    close_old_connections()

    try:
        # Ограничиваем ожидание блокировки,
        # чтобы тест не завис при регрессии.
        with connections["default"].cursor() as cursor:
            cursor.execute(
                "SET lock_timeout = '2s'"
            )
            cursor.execute(
                "SET statement_timeout = '5s'"
            )

        notification = claim_next_notification()

        if notification is None:
            return None

        return notification.pk

    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_locked_notification_is_skipped(
    create_notification,
):
    now = timezone.now()

    first = create_notification(
        next_attempt_at=(
            now - timedelta(minutes=2)
        ),
    )

    second = create_notification(
        next_attempt_at=(
            now - timedelta(minutes=1)
        ),
    )

    with ThreadPoolExecutor(max_workers=1) as pool:
        with transaction.atomic():
            EmailNotification.objects.select_for_update().get(
                pk=first.pk,
            )

            future = pool.submit(
                claim_in_separate_connection
            )

            claimed_pk = future.result(timeout=10)

            assert claimed_pk == second.pk

    first.refresh_from_db()
    second.refresh_from_db()

    assert (
        first.status
        == EmailNotification.Status.PENDING
    )

    assert (
        second.status
        == EmailNotification.Status.PROCESSING
    )


@pytest.mark.django_db(transaction=True)
def test_parallel_workers_cannot_claim_same_notification(
    create_notification,
):
    notification = create_notification()

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(
            claim_in_separate_connection
        )

        second_future = pool.submit(
            claim_in_separate_connection
        )

        results = [
            first_future.result(timeout=10),
            second_future.result(timeout=10),
        ]

    assert results.count(notification.pk) == 1
    assert results.count(None) == 1

    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.PROCESSING
    )

    assert notification.attempts == 1
