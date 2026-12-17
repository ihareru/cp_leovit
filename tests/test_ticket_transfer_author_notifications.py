from datetime import timedelta

import pytest

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.services import (
    enqueue_ticket_transferred_author_notification,
)
from apps.organization.models import (
    Department,
    DepartmentMembership,
)
from apps.tickets import services as ticket_services
from apps.tickets.models import (
    Ticket,
    TicketDepartmentTransferHistory,
)
from apps.tickets.services import (
    get_ticket_transfer_revision,
    transfer_ticket,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def transfer_notification_data(django_user_model):
    author = django_user_model.objects.create_user(
        username="transfer_notification_author",
        email="transfer_author@example.com",
        password="TestPassword123!",
        first_name="Иван",
        last_name="Иванов",
    )

    manager = django_user_model.objects.create_user(
        username="transfer_notification_manager",
        email="transfer_manager@example.com",
        password="TestPassword123!",
        first_name="Пётр",
        last_name="Петров",
    )

    source = Department.objects.create(
        name="Отдел ИТ",
        code="transfer-notify-it",
        notification_email="it@example.com",
    )

    target = Department.objects.create(
        name="Отдел 1С",
        code="transfer-notify-1c",
        notification_email="1c@example.com",
    )

    for department in (source, target):
        DepartmentMembership.objects.create(
            user=manager,
            department=department,
            role=DepartmentMembership.Role.MANAGER,
        )

    ticket = Ticket.objects.create(
        author=author,
        department=source,
        title="Ошибка проведения документа",
        description="Не проводится документ в 1С.",
        requested_due_date=(
            timezone.localdate() + timedelta(days=7)
        ),
    )

    return {
        "author": author,
        "manager": manager,
        "source": source,
        "target": target,
        "ticket": ticket,
    }


def perform_transfer(
    data,
    *,
    destination=None,
    actor=None,
    reason="Вопрос относится к системе 1С.",
):
    ticket = data["ticket"]
    ticket.refresh_from_db()

    destination = (
        destination
        if destination is not None
        else data["target"]
    )

    actor = (
        actor
        if actor is not None
        else data["manager"]
    )

    return transfer_ticket(
        ticket_id=ticket.pk,
        new_department_id=destination.pk,
        actor=actor,
        reason=reason,
        expected_department_id=ticket.department_id,
        expected_updated_at=ticket.updated_at,
        expected_transfer_revision=(
            get_ticket_transfer_revision(
                ticket.pk,
            )
        ),
    )


def author_notifications(ticket):
    return EmailNotification.objects.filter(
        ticket=ticket,
        event=(
            EmailNotification.Event
            .TICKET_TRANSFERRED_AUTHOR
        ),
    )

def test_transfer_creates_author_notification(
    transfer_notification_data,
    mailoutbox,
):
    data = transfer_notification_data

    ticket = perform_transfer(data)

    notification = author_notifications(ticket).get()

    assert notification.ticket_number == ticket.number
    assert notification.recipient == data["author"].email

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )

    assert notification.attempts == 0
    assert notification.next_attempt_at is not None
    assert notification.sent_at is None

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 3

    assert len(mailoutbox) == 0

def test_transfer_notification_contents(
    transfer_notification_data,
    settings,
):
    data = transfer_notification_data

    settings.PORTAL_BASE_URL = (
        "https://portal.example.com"
    )

    reason = "Необходима консультация специалиста 1С."

    ticket = perform_transfer(
        data,
        reason=reason,
    )

    notification = author_notifications(ticket).get()

    assert (
        f"№{ticket.number} переадресована"
        in notification.subject
    )

    assert ticket.title in notification.body

    assert (
        f"Предыдущее подразделение: {data['source'].name}"
        in notification.body
    )

    assert (
        f"Новое подразделение: {data['target'].name}"
        in notification.body
    )

    assert str(data["manager"]) in notification.body
    assert reason in notification.body
    assert "Создана" in notification.body

    assert (
        "Срок выполнения при переадресации сохранён."
        in notification.body
    )

    assert (
        f"https://portal.example.com/tickets/{ticket.number}/"
        in notification.body
    )

def test_transfer_notification_deduplication_key(
    transfer_notification_data,
):
    ticket = perform_transfer(
        transfer_notification_data,
    )

    history = TicketDepartmentTransferHistory.objects.get(
        ticket=ticket,
    )

    notification = author_notifications(ticket).get()

    assert notification.deduplication_key == (
        f"ticket:{ticket.pk}:"
        f"transfer:{history.pk}:author"
    )

def test_transfer_notification_is_idempotent(
    transfer_notification_data,
):
    ticket = perform_transfer(
        transfer_notification_data,
    )

    history = TicketDepartmentTransferHistory.objects.get(
        ticket=ticket,
    )

    original = author_notifications(ticket).get()

    notification, created = (
        enqueue_ticket_transferred_author_notification(
            transfer_id=history.pk,
        )
    )

    assert created is False
    assert notification.pk == original.pk

    assert author_notifications(ticket).count() == 1

def test_multiple_transfers_create_distinct_notifications(
    transfer_notification_data,
):
    data = transfer_notification_data

    perform_transfer(
        data,
        destination=data["target"],
        reason="Первая переадресация",
    )

    perform_transfer(
        data,
        destination=data["source"],
        reason="Вторая переадресация",
    )

    ticket = perform_transfer(
        data,
        destination=data["target"],
        reason="Третья переадресация",
    )

    notifications = list(
        author_notifications(ticket).order_by("pk")
    )

    assert len(notifications) == 3

    assert len({
        item.deduplication_key
        for item in notifications
    }) == 3

    assert (
        "Первая переадресация"
        in notifications[0].body
    )

    assert (
        "Вторая переадресация"
        in notifications[1].body
    )

    assert (
        "Третья переадресация"
        in notifications[2].body
    )

    assert all(
        item.recipient == data["author"].email
        for item in notifications
    )

def test_notification_uses_specific_transfer_history(
    transfer_notification_data,
):
    data = transfer_notification_data

    ticket = perform_transfer(
        data,
        destination=data["target"],
        reason="Первоначальная причина",
    )

    first_history = (
        TicketDepartmentTransferHistory.objects
        .filter(ticket=ticket)
        .order_by("pk")
        .first()
    )

    first_notification = (
        author_notifications(ticket).get()
    )

    perform_transfer(
        data,
        destination=data["source"],
        reason="Возврат заявки",
    )

    # Удаляем запись исключительно в рамках теста,
    # чтобы проверить повторное формирование письма
    # для старого события истории.
    first_notification.delete()

    notification, created = (
        enqueue_ticket_transferred_author_notification(
            transfer_id=first_history.pk,
        )
    )

    assert created is True

    assert (
        f"Предыдущее подразделение: {data['source'].name}"
        in notification.body
    )

    assert (
        f"Новое подразделение: {data['target'].name}"
        in notification.body
    )

    assert "Первоначальная причина" in notification.body
    assert "Возврат заявки" not in notification.body

def test_transfer_notification_is_snapshot(
    transfer_notification_data,
):
    data = transfer_notification_data

    ticket = perform_transfer(data)

    notification = author_notifications(ticket).get()

    original_recipient = notification.recipient
    original_subject = notification.subject
    original_body = notification.body

    author_model = type(data["author"])

    author_model.objects.filter(
        pk=data["author"].pk,
    ).update(
        email="changed_author@example.com",
    )

    Ticket.objects.filter(
        pk=ticket.pk,
    ).update(
        title="Изменённое название",
    )

    history = TicketDepartmentTransferHistory.objects.get(
        ticket=ticket,
    )

    repeated, created = (
        enqueue_ticket_transferred_author_notification(
            transfer_id=history.pk,
        )
    )

    assert created is False
    assert repeated.pk == notification.pk

    notification.refresh_from_db()

    assert notification.recipient == original_recipient
    assert notification.subject == original_subject
    assert notification.body == original_body

@pytest.mark.parametrize(
    "email",
    [
        "",
        "invalid-email",
    ],
)
def test_invalid_author_email_does_not_block_transfer(
    transfer_notification_data,
    email,
    mailoutbox,
):
    data = transfer_notification_data

    author_model = type(data["author"])

    author_model.objects.filter(
        pk=data["author"].pk,
    ).update(
        email=email,
    )

    ticket = perform_transfer(data)

    ticket.refresh_from_db()

    assert ticket.department_id == data["target"].pk
    assert ticket.status == Ticket.Status.CREATED

    notification = author_notifications(ticket).get()

    assert (
        notification.status
        == EmailNotification.Status.SKIPPED
    )

    assert notification.recipient == ""
    assert notification.last_error
    assert notification.attempts == 0
    assert notification.next_attempt_at is None

    assert len(mailoutbox) == 0

def test_transfer_notification_normalizes_email(
    transfer_notification_data,
):
    data = transfer_notification_data

    author_model = type(data["author"])

    author_model.objects.filter(
        pk=data["author"].pk,
    ).update(
        email="  transfer_author@example.com  ",
    )

    ticket = perform_transfer(data)

    notification = author_notifications(ticket).get()

    assert (
        notification.recipient
        == "transfer_author@example.com"
    )

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )

def test_forbidden_transfer_does_not_enqueue_notification(
    transfer_notification_data,
):
    data = transfer_notification_data

    with pytest.raises(PermissionDenied):
        perform_transfer(
            data,
            actor=data["author"],
        )

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department_id == data["source"].pk

    assert not author_notifications(ticket).exists()

    assert not (
        TicketDepartmentTransferHistory.objects
        .filter(ticket=ticket)
        .exists()
    )

def test_notification_failure_rolls_back_transfer(
    transfer_notification_data,
    monkeypatch,
):
    data = transfer_notification_data

    original_enqueue = (
        ticket_services
        .enqueue_ticket_transferred_author_notification
    )

    def broken_enqueue(*, transfer_id):
        original_enqueue(
            transfer_id=transfer_id,
        )

        raise RuntimeError(
            "Simulated notification failure",
        )

    monkeypatch.setattr(
        ticket_services,
        "enqueue_ticket_transferred_author_notification",
        broken_enqueue,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated notification failure",
    ):
        perform_transfer(data)

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department_id == data["source"].pk
    assert ticket.status == Ticket.Status.CREATED

    assert not author_notifications(ticket).exists()

    assert not (
        TicketDepartmentTransferHistory.objects
        .filter(ticket=ticket)
        .exists()
    )

    assert EmailNotification.objects.filter(
        ticket=ticket,
        event=EmailNotification.Event.TICKET_CREATED,
    ).count() == 1

def test_outer_transaction_rolls_back_notification(
    transfer_notification_data,
):
    data = transfer_notification_data

    with pytest.raises(RuntimeError):
        with transaction.atomic():
            ticket = perform_transfer(data)

            assert author_notifications(ticket).exists()

            raise RuntimeError(
                "Rollback outer transaction",
            )

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department_id == data["source"].pk

    assert not author_notifications(ticket).exists()

    assert not (
        TicketDepartmentTransferHistory.objects
        .filter(ticket=ticket)
        .exists()
    )

