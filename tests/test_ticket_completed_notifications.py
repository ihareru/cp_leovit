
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
    enqueue_ticket_completed_notification,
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
    take_ticket,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def author(django_user_model):
    return django_user_model.objects.create_user(
        username="completed_author",
        email="author@example.com",
        password="TestPassword123!",
        first_name="Иван",
        last_name="Иванов",
    )


@pytest.fixture
def department():
    return Department.objects.create(
        name="Отдел исполнения",
        code="completed_it",
        notification_email="it@example.com",
    )


@pytest.fixture
def executor(django_user_model, department):
    user = django_user_model.objects.create_user(
        username="completed_executor",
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
        username="completed_manager",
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
        title="Проверка исполнения заявки",
        description="Тест уведомления об исполнении",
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


def completion_notifications(ticket):
    return EmailNotification.objects.filter(
        ticket=ticket,
        event=EmailNotification.Event.TICKET_COMPLETED,
    )


def test_completion_creates_notification(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
        comment="Работа выполнена.",
    )

    notification = completion_notifications(ticket).get()

    assert ticket.status == Ticket.Status.COMPLETED
    assert notification.status == EmailNotification.Status.PENDING
    assert notification.attempts == 0
    assert notification.next_attempt_at is not None


def test_completion_notification_recipient_is_author(
    in_progress_ticket,
    executor,
    author,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    notification = completion_notifications(ticket).get()

    assert notification.recipient == author.email
    assert notification.recipient != executor.email
    assert notification.recipient != (
        ticket.department.notification_email
    )


def test_completion_notification_contains_ticket_details(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    notification = completion_notifications(ticket).get()

    assert f"№{ticket.number}" in notification.subject
    assert ticket.title in notification.body
    assert ticket.department.name in notification.body
    assert "Статус: Исполнена" in notification.body
    assert str(executor) in notification.body


def test_completion_notification_contains_comment(
    in_progress_ticket,
    executor,
):
    comment = "Неисправность устранена."

    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
        comment=comment,
    )

    notification = completion_notifications(ticket).get()

    assert comment in notification.body


def test_completion_without_comment(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
        comment="",
    )

    notification = completion_notifications(ticket).get()

    assert "Комментарий не указан." in notification.body


def test_completion_comment_is_normalized(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
        comment="  Работа выполнена.  ",
    )

    notification = completion_notifications(ticket).get()

    history = TicketActionHistory.objects.get(
        ticket=ticket,
        action=TicketActionHistory.Action.COMPLETED,
    )

    assert history.comment == "Работа выполнена."
    assert (
        "Результат выполнения:\nРабота выполнена.\n"
        in notification.body
    )


def test_completion_notification_contains_ticket_url(
    in_progress_ticket,
    executor,
    settings,
):
    settings.PORTAL_BASE_URL = (
        "https://portal.example.com"
    )

    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    notification = completion_notifications(ticket).get()

    assert (
        f"https://portal.example.com/tickets/{ticket.number}/"
        in notification.body
    )


def test_completion_notification_contains_completed_at(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    notification = completion_notifications(ticket).get()

    completed_at = timezone.localtime(
        ticket.completed_at
    ).strftime("%d.%m.%Y %H:%M")

    assert (
        f"Дата исполнения: {completed_at}"
        in notification.body
    )


def test_manager_can_complete_and_notify(
    in_progress_ticket,
    executor,
    manager,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=manager,
        comment="Работа проверена.",
    )

    notification = completion_notifications(ticket).get()

    assert ticket.status == Ticket.Status.COMPLETED
    assert f"Исполнитель: {executor}" in notification.body
    assert f"Завершил заявку: {manager}" in notification.body


def test_missing_author_email_is_skipped(
    in_progress_ticket,
    executor,
    author,
):
    author.email = ""
    author.save(update_fields=["email"])

    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    notification = completion_notifications(ticket).get()

    assert ticket.status == Ticket.Status.COMPLETED
    assert notification.status == EmailNotification.Status.SKIPPED
    assert notification.recipient == ""
    assert notification.next_attempt_at is None
    assert notification.attempts == 0
    assert notification.last_error


def test_invalid_author_email_is_skipped(
    in_progress_ticket,
    executor,
    author,
):
    author.email = "invalid-email"
    author.save(update_fields=["email"])

    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    notification = completion_notifications(ticket).get()

    assert ticket.status == Ticket.Status.COMPLETED
    assert notification.status == EmailNotification.Status.SKIPPED
    assert notification.recipient == ""
    assert notification.next_attempt_at is None
    assert notification.last_error


def test_completion_notification_key(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    notification = completion_notifications(ticket).get()

    assert notification.deduplication_key == (
        f"ticket:{ticket.pk}:completed"
    )


def test_completion_enqueue_is_idempotent(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
        comment="Первоначальный результат.",
    )

    original = completion_notifications(ticket).get()

    notification, created = (
        enqueue_ticket_completed_notification(
            ticket_id=ticket.pk,
            actor=executor,
            comment="Другой результат.",
        )
    )

    assert created is False
    assert notification.pk == original.pk
    assert notification.body == original.body
    assert completion_notifications(ticket).count() == 1


def test_repeated_completion_does_not_duplicate_notification(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    with pytest.raises(ValidationError):
        complete_ticket(
            ticket_id=ticket.pk,
            actor=executor,
        )

    assert completion_notifications(ticket).count() == 1


def test_created_ticket_cannot_generate_completion_notification(
    ticket,
    executor,
):
    with pytest.raises(ValidationError):
        enqueue_ticket_completed_notification(
            ticket_id=ticket.pk,
            actor=executor,
        )

    assert not completion_notifications(ticket).exists()


def test_unauthorized_completion_does_not_notify(
    in_progress_ticket,
    author,
):
    with pytest.raises(PermissionDenied):
        complete_ticket(
            ticket_id=in_progress_ticket.pk,
            actor=author,
        )

    in_progress_ticket.refresh_from_db()

    assert (
        in_progress_ticket.status
        == Ticket.Status.IN_PROGRESS
    )

    assert not completion_notifications(
        in_progress_ticket
    ).exists()


def test_taking_ticket_does_not_create_completion_notification(
    in_progress_ticket,
):
    assert not completion_notifications(
        in_progress_ticket
    ).exists()


def test_completion_notification_rollback(
    in_progress_ticket,
    executor,
):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            complete_ticket(
                ticket_id=in_progress_ticket.pk,
                actor=executor,
            )

            raise RuntimeError("Rollback test")

    in_progress_ticket.refresh_from_db()

    assert (
        in_progress_ticket.status
        == Ticket.Status.IN_PROGRESS
    )
    assert in_progress_ticket.completed_at is None

    assert not completion_notifications(
        in_progress_ticket
    ).exists()

    assert not TicketActionHistory.objects.filter(
        ticket=in_progress_ticket,
        action=TicketActionHistory.Action.COMPLETED,
    ).exists()


def test_enqueue_failure_rolls_back_completion(
    in_progress_ticket,
    executor,
):
    with patch(
        "apps.tickets.services."
        "enqueue_ticket_completed_notification",
        side_effect=RuntimeError("Queue failure"),
    ):
        with pytest.raises(
            RuntimeError,
            match="Queue failure",
        ):
            complete_ticket(
                ticket_id=in_progress_ticket.pk,
                actor=executor,
            )

    in_progress_ticket.refresh_from_db()

    assert (
        in_progress_ticket.status
        == Ticket.Status.IN_PROGRESS
    )
    assert in_progress_ticket.completed_at is None

    assert not completion_notifications(
        in_progress_ticket
    ).exists()

    assert not TicketActionHistory.objects.filter(
        ticket=in_progress_ticket,
        action=TicketActionHistory.Action.COMPLETED,
    ).exists()


def test_completion_does_not_send_email_immediately(
    in_progress_ticket,
    executor,
    mailoutbox,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
    )

    assert len(mailoutbox) == 0
    assert completion_notifications(ticket).count() == 1


def test_created_and_completed_notifications_coexist(
    in_progress_ticket,
    executor,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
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
        EmailNotification.Event.TICKET_COMPLETED,
    }


def test_completion_notification_is_snapshot(
    in_progress_ticket,
    executor,
    author,
):
    ticket = complete_ticket(
        ticket_id=in_progress_ticket.pk,
        actor=executor,
        comment="Работа выполнена.",
    )

    notification = completion_notifications(ticket).get()

    original_body = notification.body
    original_recipient = notification.recipient

    author.email = "new-author@example.com"
    author.save(update_fields=["email"])

    ticket.title = "Изменённое название"
    ticket.save(update_fields=["title"])

    notification.refresh_from_db()

    assert notification.body == original_body
    assert notification.recipient == original_recipient
