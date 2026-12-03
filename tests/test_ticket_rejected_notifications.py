
from datetime import timedelta
from unittest.mock import patch

import pytest

from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import transaction
from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.services import (
    enqueue_ticket_rejected_notification,
)
from apps.organization.models import (
    Department,
    DepartmentMembership,
)
from apps.tickets.models import (
    Ticket,
    TicketActionHistory,
)
from apps.tickets.services import (
    complete_ticket,
    reject_ticket,
    take_ticket,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def author(django_user_model):
    return django_user_model.objects.create_user(
        username="rejected_author",
        email="author@example.com",
        password="TestPassword123!",
        first_name="Иван",
        last_name="Иванов",
    )


@pytest.fixture
def department():
    return Department.objects.create(
        name="Отдел отклонения",
        code="rejected_it",
        notification_email="it@example.com",
    )


@pytest.fixture
def executor(django_user_model, department):
    user = django_user_model.objects.create_user(
        username="rejected_executor",
        email="executor@example.com",
        password="TestPassword123!",
        first_name="Пётр",
        last_name="Петров",
    )

    DepartmentMembership.objects.create(
        user=user,
        department=department,
        role=DepartmentMembership.Role.EXECUTOR,
        is_active=True,
    )

    return user


@pytest.fixture
def manager(django_user_model, department):
    user = django_user_model.objects.create_user(
        username="rejected_manager",
        email="manager@example.com",
        password="TestPassword123!",
        first_name="Сергей",
        last_name="Сергеев",
    )

    DepartmentMembership.objects.create(
        user=user,
        department=department,
        role=DepartmentMembership.Role.MANAGER,
        is_active=True,
    )

    return user


@pytest.fixture
def ticket(author, department):
    return Ticket.objects.create(
        author=author,
        department=department,
        title="Проверка отклонения заявки",
        description="Тест уведомления об отклонении",
        requested_due_date=(
            timezone.localdate()
            + timedelta(days=7)
        ),
    )


@pytest.fixture
def in_progress_ticket(ticket, executor):
    return take_ticket(
        ticket_id=ticket.pk,
        actor=executor,
    )


def rejection_notifications(ticket):
    return EmailNotification.objects.filter(
        ticket=ticket,
        event=EmailNotification.Event.TICKET_REJECTED,
    )


def test_rejection_creates_notification(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notification = rejection_notifications(ticket).get()

    assert ticket.status == Ticket.Status.REJECTED
    assert notification.status == EmailNotification.Status.PENDING
    assert notification.attempts == 0
    assert notification.next_attempt_at is not None


def test_rejection_notification_recipient_is_author(
    ticket,
    manager,
    author,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notification = rejection_notifications(ticket).get()

    assert notification.recipient == author.email
    assert notification.recipient != manager.email
    assert notification.recipient != (
        ticket.department.notification_email
    )


def test_rejection_notification_contains_ticket_details(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notification = rejection_notifications(ticket).get()

    assert f"№{ticket.number}" in notification.subject
    assert "отклонена" in notification.subject
    assert ticket.title in notification.body
    assert ticket.department.name in notification.body
    assert "Статус: Отклонена" in notification.body
    assert (
        f"Отклонил заявку: {manager}"
        in notification.body
    )


def test_rejection_notification_contains_reason(
    ticket,
    manager,
):
    reason = "Отсутствует согласование руководителя."

    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason=reason,
    )

    notification = rejection_notifications(ticket).get()

    assert (
        f"Причина отклонения:\n{reason}"
        in notification.body
    )


def test_rejection_reason_is_normalized(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="  Заявка не согласована.  ",
    )

    notification = rejection_notifications(ticket).get()

    history = TicketActionHistory.objects.get(
        ticket=ticket,
        action=TicketActionHistory.Action.REJECTED,
    )

    assert history.comment == "Заявка не согласована."

    assert (
        "Причина отклонения:\n"
        "Заявка не согласована.\n"
        in notification.body
    )


@pytest.mark.parametrize(
    "reason",
    ["", "   "],
)
def test_rejection_without_reason_does_not_notify(
    ticket,
    manager,
    reason,
):
    with pytest.raises(ValidationError):
        reject_ticket(
            ticket_id=ticket.pk,
            actor=manager,
            reason=reason,
        )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.CREATED
    assert not rejection_notifications(ticket).exists()

    assert not TicketActionHistory.objects.filter(
        ticket=ticket,
        action=TicketActionHistory.Action.REJECTED,
    ).exists()


def test_rejection_notification_contains_ticket_url(
    ticket,
    manager,
    settings,
):
    settings.PORTAL_BASE_URL = (
        "https://portal.example.com"
    )

    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notification = rejection_notifications(ticket).get()

    assert (
        f"https://portal.example.com/tickets/{ticket.number}/"
        in notification.body
    )


def test_rejection_without_assignee(
    ticket,
    manager,
):
    assert ticket.assignee_id is None

    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    assert ticket.status == Ticket.Status.REJECTED
    assert rejection_notifications(ticket).count() == 1


def test_rejection_of_in_progress_ticket(
    in_progress_ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=manager,
        reason="Выполнение заявки отменено.",
    )

    notification = rejection_notifications(ticket).get()

    assert ticket.status == Ticket.Status.REJECTED
    assert notification.status == EmailNotification.Status.PENDING
    assert "Выполнение заявки отменено." in notification.body


def test_missing_author_email_is_skipped(
    ticket,
    manager,
    author,
):
    author.email = ""
    author.save(update_fields=["email"])

    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notification = rejection_notifications(ticket).get()

    assert ticket.status == Ticket.Status.REJECTED
    assert notification.status == EmailNotification.Status.SKIPPED
    assert notification.recipient == ""
    assert notification.next_attempt_at is None
    assert notification.attempts == 0
    assert notification.last_error
    assert "Заявка не согласована." in notification.body


def test_invalid_author_email_is_skipped(
    ticket,
    manager,
    author,
):
    author.email = "invalid-email"
    author.save(update_fields=["email"])

    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notification = rejection_notifications(ticket).get()

    assert ticket.status == Ticket.Status.REJECTED
    assert notification.status == EmailNotification.Status.SKIPPED
    assert notification.recipient == ""
    assert notification.next_attempt_at is None
    assert notification.last_error


def test_rejection_notification_key(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notification = rejection_notifications(ticket).get()

    assert notification.deduplication_key == (
        f"ticket:{ticket.pk}:rejected"
    )


def test_rejection_enqueue_is_idempotent(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Первоначальная причина.",
    )

    original = rejection_notifications(ticket).get()

    notification, created = (
        enqueue_ticket_rejected_notification(
            ticket_id=ticket.pk,
            actor=manager,
            reason="Другая причина.",
        )
    )

    assert created is False
    assert notification.pk == original.pk
    assert notification.body == original.body
    assert rejection_notifications(ticket).count() == 1


def test_repeated_rejection_does_not_duplicate_notification(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Первоначальная причина.",
    )

    with pytest.raises(ValidationError):
        reject_ticket(
            ticket_id=ticket.pk,
            actor=manager,
            reason="Повторное отклонение.",
        )

    assert rejection_notifications(ticket).count() == 1


def test_created_ticket_cannot_generate_rejection_notification(
    ticket,
    manager,
):
    with pytest.raises(ValidationError):
        enqueue_ticket_rejected_notification(
            ticket_id=ticket.pk,
            actor=manager,
            reason="Заявка не согласована.",
        )

    assert not rejection_notifications(ticket).exists()


def test_enqueue_requires_rejection_reason(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Первоначальная причина.",
    )

    with pytest.raises(ValidationError):
        enqueue_ticket_rejected_notification(
            ticket_id=ticket.pk,
            actor=manager,
            reason="   ",
        )

    assert rejection_notifications(ticket).count() == 1


def test_author_cannot_reject_and_notify(
    ticket,
    author,
):
    with pytest.raises(PermissionDenied):
        reject_ticket(
            ticket_id=ticket.pk,
            actor=author,
            reason="Попытка отклонения.",
        )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.CREATED
    assert not rejection_notifications(ticket).exists()


def test_executor_cannot_reject_and_notify(
    in_progress_ticket,
    executor,
):
    with pytest.raises(PermissionDenied):
        reject_ticket(
            ticket_id=in_progress_ticket.pk,
            actor=executor,
            reason="Попытка отклонения.",
        )

    in_progress_ticket.refresh_from_db()

    assert (
        in_progress_ticket.status
        == Ticket.Status.IN_PROGRESS
    )

    assert not rejection_notifications(
        in_progress_ticket
    ).exists()


def test_completed_ticket_cannot_be_rejected(
    in_progress_ticket,
    executor,
    manager,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
        comment="Работа выполнена.",
    )

    with pytest.raises(ValidationError):
        reject_ticket(
            ticket_id=ticket.pk,
            actor=manager,
            reason="Попытка отклонения.",
        )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.COMPLETED
    assert not rejection_notifications(ticket).exists()


def test_rejection_notification_rollback(
    ticket,
    manager,
):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            reject_ticket(
                ticket_id=ticket.pk,
                actor=manager,
                reason="Заявка не согласована.",
            )

            raise RuntimeError("Rollback test")

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.CREATED
    assert not rejection_notifications(ticket).exists()

    assert not TicketActionHistory.objects.filter(
        ticket=ticket,
        action=TicketActionHistory.Action.REJECTED,
    ).exists()


def test_enqueue_failure_rolls_back_rejection(
    ticket,
    manager,
):
    with patch(
        "apps.tickets.services."
        "enqueue_ticket_rejected_notification",
        side_effect=RuntimeError("Queue failure"),
    ):
        with pytest.raises(
            RuntimeError,
            match="Queue failure",
        ):
            reject_ticket(
                ticket_id=ticket.pk,
                actor=manager,
                reason="Заявка не согласована.",
            )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.CREATED
    assert not rejection_notifications(ticket).exists()

    assert not TicketActionHistory.objects.filter(
        ticket=ticket,
        action=TicketActionHistory.Action.REJECTED,
    ).exists()


def test_rejection_does_not_send_email_immediately(
    ticket,
    manager,
    mailoutbox,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    assert len(mailoutbox) == 0
    assert rejection_notifications(ticket).count() == 1


def test_created_and_rejected_notifications_coexist(
    ticket,
    manager,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Заявка не согласована.",
    )

    notifications = EmailNotification.objects.filter(
        ticket=ticket,
    )

    assert notifications.count() == 2

    assert set(
        notifications.values_list(
            "event",
            flat=True,
        )
    ) == {
        EmailNotification.Event.TICKET_CREATED,
        EmailNotification.Event.TICKET_REJECTED,
    }


def test_rejection_notification_is_snapshot(
    ticket,
    manager,
    author,
):
    ticket = reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Первоначальная причина.",
    )

    notification = rejection_notifications(ticket).get()

    original_body = notification.body
    original_recipient = notification.recipient

    author.email = "new-author@example.com"
    author.save(update_fields=["email"])

    ticket.title = "Изменённое название"
    ticket.save(update_fields=["title"])

    notification.refresh_from_db()

    assert notification.body == original_body
    assert notification.recipient == original_recipient
