
import uuid

from datetime import timedelta

import pytest

from django.db import IntegrityError, transaction
from django.utils import timezone

from apps.notifications.models import (
    EmailNotification,
)
from apps.organization.models import Department
from apps.tickets.models import Ticket


pytestmark = pytest.mark.django_db


@pytest.fixture
def ticket(django_user_model):
    author = django_user_model.objects.create_user(
        username="notification_author",
        email="author@example.com",
        password="TestPassword123!",
    )

    department = Department.objects.create(
        name="ИТ",
        code="notification_it",
        notification_email="it@example.com",
    )

    ticket = Ticket.objects.create(
        author=author,
        department=department,
        title="Тестовая заявка",
        description="Проверка уведомлений",
        requested_due_date=(
            timezone.localdate()
            + timedelta(days=7)
        ),
    )

    # Изолируем тесты модели очереди от механизма
    # автоматического создания уведомлений.
    EmailNotification.objects.filter(
        ticket=ticket,
    ).delete()

    return ticket


@pytest.fixture
def create_notification(ticket):

    def factory(**kwargs):
        data = {
            "ticket": ticket,
            "ticket_number": ticket.number,
            "event": (
                EmailNotification.Event.TICKET_CREATED
            ),
            "recipient": "it@example.com",
            "subject": (
                f"Новая заявка №{ticket.number}"
            ),
            "body": "Создана тестовая заявка.",
            "deduplication_key": (
                f"ticket:{ticket.pk}:created"
            ),
        }

        data.update(kwargs)

        return EmailNotification.objects.create(
            **data,
        )

    return factory


def test_create_notification(
    create_notification,
    ticket,
):
    notification = create_notification()

    assert notification.pk is not None
    assert notification.ticket == ticket
    assert notification.ticket_number == ticket.number
    assert notification.recipient == "it@example.com"


def test_default_notification_status(
    create_notification,
):
    notification = create_notification()

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )


def test_default_attempts(
    create_notification,
):
    notification = create_notification()

    assert notification.attempts == 0
    assert notification.max_attempts == 5


def test_default_next_attempt(
    create_notification,
):
    before = timezone.now()

    notification = create_notification()

    after = timezone.now()

    assert (
        before
        <= notification.next_attempt_at
        <= after
    )


def test_default_max_attempts_from_settings(
    create_notification,
    settings,
):
    settings.EMAIL_NOTIFICATION_MAX_ATTEMPTS = 7

    notification = create_notification()

    assert notification.max_attempts == 7


def test_duplicate_notification_is_rejected(
    create_notification,
):
    create_notification()

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification()


def test_different_notification_events(
    create_notification,
    ticket,
):
    create_notification()

    create_notification(
        event=(
            EmailNotification.Event.TICKET_COMPLETED
        ),
        recipient="author@example.com",
        deduplication_key=(
            f"ticket:{ticket.pk}:completed"
        ),
    )

    assert (
        EmailNotification.objects.filter(
            ticket=ticket,
        ).count()
        == 2
    )


def test_zero_max_attempts_is_rejected(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                max_attempts=0,
            )


def test_attempts_cannot_exceed_limit(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                attempts=6,
                max_attempts=5,
            )


def test_pending_requires_available_attempts(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                attempts=5,
                max_attempts=5,
            )


def test_invalid_status_is_rejected(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status="invalid",
            )


def test_invalid_event_is_rejected(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                event="invalid",
            )


def test_pending_requires_recipient(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                recipient="",
            )


def test_skipped_may_have_no_recipient(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.SKIPPED,
        recipient="",
        next_attempt_at=None,
        last_error="Email отдела не указан.",
    )

    assert notification.pk is not None
    assert notification.is_terminal
    assert notification.attempts == 0


def test_skipped_requires_reason(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status=(
                    EmailNotification.Status.SKIPPED
                ),
                recipient="",
                next_attempt_at=None,
                last_error="",
            )


def test_skipped_cannot_have_attempts(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status=(
                    EmailNotification.Status.SKIPPED
                ),
                next_attempt_at=None,
                last_error="Email не указан.",
                attempts=1,
            )


def test_sent_requires_sent_at(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status=EmailNotification.Status.SENT,
                attempts=1,
                next_attempt_at=None,
                sent_at=None,
            )


def test_successful_sent_notification(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.SENT,
        attempts=1,
        next_attempt_at=None,
        sent_at=timezone.now(),
    )

    assert notification.sent_at is not None
    assert notification.is_terminal


def test_pending_cannot_have_sent_at(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                sent_at=timezone.now(),
            )


def test_processing_requires_token(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status=(
                    EmailNotification.Status.PROCESSING
                ),
                next_attempt_at=None,
                processing_started_at=timezone.now(),
                processing_token=None,
            )


def test_processing_requires_started_at(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status=(
                    EmailNotification.Status.PROCESSING
                ),
                next_attempt_at=None,
                processing_started_at=None,
                processing_token=uuid.uuid4(),
            )


def test_valid_processing_notification(
    create_notification,
):
    token = uuid.uuid4()

    notification = create_notification(
        status=EmailNotification.Status.PROCESSING,
        processing_started_at=timezone.now(),
        processing_token=token,
        next_attempt_at=None,
        attempts=1,
    )

    assert notification.processing_token == token

    assert (
        notification.processing_started_at
        is not None
    )

    assert not notification.is_terminal


def test_pending_cannot_have_processing_token(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                processing_token=uuid.uuid4(),
            )


def test_pending_requires_schedule(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                next_attempt_at=None,
            )


def test_retry_requires_schedule(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status=EmailNotification.Status.RETRY,
                attempts=1,
                next_attempt_at=None,
            )


def test_valid_retry_notification(
    create_notification,
):
    next_attempt = (
        timezone.now()
        + timedelta(minutes=5)
    )

    notification = create_notification(
        status=EmailNotification.Status.RETRY,
        attempts=2,
        next_attempt_at=next_attempt,
    )

    assert (
        notification.next_attempt_at
        == next_attempt
    )

    assert notification.remaining_attempts == 3


def test_failed_notification_is_terminal(
    create_notification,
):
    notification = create_notification(
        status=EmailNotification.Status.FAILED,
        attempts=5,
        next_attempt_at=None,
        last_error="ActiveSyncError",
    )

    assert notification.is_terminal
    assert notification.remaining_attempts == 0


def test_terminal_cannot_have_schedule(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                status=EmailNotification.Status.FAILED,
                attempts=5,
                next_attempt_at=timezone.now(),
            )


def test_empty_deduplication_key_is_rejected(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                deduplication_key="",
            )


def test_zero_ticket_number_is_rejected(
    create_notification,
):
    with pytest.raises(IntegrityError):
        with transaction.atomic():
            create_notification(
                ticket_number=0,
            )


def test_notification_survives_ticket_deletion(
    create_notification,
    ticket,
):
    notification = create_notification()

    ticket_number = ticket.number

    ticket.delete()

    notification.refresh_from_db()

    assert notification.ticket is None

    assert (
        notification.ticket_number
        == ticket_number
    )


def test_notification_transaction_rollback(
    create_notification,
):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            create_notification()

            raise RuntimeError(
                "Test rollback"
            )

    assert EmailNotification.objects.count() == 0


def test_notification_string_representation(
    create_notification,
    ticket,
):
    notification = create_notification()

    assert (
        f"Заявка №{ticket.number}"
        in str(notification)
    )

    assert (
        "Создание заявки"
        in str(notification)
    )


def test_remaining_attempts(
    create_notification,
):
    notification = create_notification(
        attempts=2,
        max_attempts=5,
    )

    assert notification.remaining_attempts == 3


def test_pending_is_not_terminal(
    create_notification,
):
    notification = create_notification()

    assert not notification.is_terminal
