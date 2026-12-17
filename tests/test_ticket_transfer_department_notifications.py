from datetime import timedelta

import pytest

from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.services import (
    enqueue_ticket_transferred_department_notification,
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
def transfer_data(django_user_model):
    author = django_user_model.objects.create_user(
        username="department_notify_author",
        email="author@example.com",
        password="TestPassword123!",
        first_name="Иван",
        last_name="Иванов",
    )

    manager = django_user_model.objects.create_user(
        username="department_notify_manager",
        email="manager@example.com",
        password="TestPassword123!",
        first_name="Пётр",
        last_name="Петров",
    )

    source = Department.objects.create(
        name="Отдел ИТ",
        code="department-notify-it",
        notification_email="it@example.com",
    )

    target = Department.objects.create(
        name="Отдел 1С",
        code="department-notify-1c",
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
    reason="Вопрос относится к сопровождению 1С.",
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
            get_ticket_transfer_revision(ticket.pk)
        ),
    )


def department_notifications(ticket):
    return EmailNotification.objects.filter(
        ticket=ticket,
        event=(
            EmailNotification.Event
            .TICKET_TRANSFERRED_DEPARTMENT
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


def test_transfer_creates_department_notification(
    transfer_data,
    mailoutbox,
):
    data = transfer_data

    original = EmailNotification.objects.get(
        ticket=data["ticket"],
        event=EmailNotification.Event.TICKET_CREATED,
    )

    ticket = perform_transfer(data)

    notification = department_notifications(ticket).get()

    assert notification.ticket_number == ticket.number

    assert (
        notification.recipient
        == data["target"].notification_email
    )

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )

    assert notification.attempts == 0
    assert notification.next_attempt_at is not None
    assert notification.sent_at is None

    assert author_notifications(ticket).count() == 1

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 3

    original.refresh_from_db()

    assert original.recipient == "it@example.com"
    assert original.status == EmailNotification.Status.PENDING

    assert len(mailoutbox) == 0


def test_department_notification_contents(
    transfer_data,
    settings,
):
    data = transfer_data

    settings.PORTAL_BASE_URL = (
        "https://portal.example.com"
    )

    reason = "Требуется специалист по сопровождению 1С."

    ticket = perform_transfer(
        data,
        reason=reason,
    )

    notification = department_notifications(ticket).get()

    assert str(ticket.number) in notification.subject
    assert ticket.title in notification.body

    assert str(data["author"]) in notification.body
    assert str(data["manager"]) in notification.body

    assert (
        f"Предыдущее подразделение: {data['source'].name}"
        in notification.body
    )

    assert (
        f"Новое подразделение: {data['target'].name}"
        in notification.body
    )

    assert reason in notification.body
    assert "Создана" in notification.body

    assert (
        ticket.due_date.strftime("%d.%m.%Y")
        in notification.body
    )

    assert (
        f"https://portal.example.com/tickets/{ticket.number}/"
        in notification.body
    )


def test_department_notification_is_idempotent(
    transfer_data,
):
    ticket = perform_transfer(transfer_data)

    history = TicketDepartmentTransferHistory.objects.get(
        ticket=ticket,
    )

    original = department_notifications(ticket).get()

    assert original.deduplication_key == (
        f"ticket:{ticket.pk}:"
        f"transfer:{history.pk}:department"
    )

    repeated, created = (
        enqueue_ticket_transferred_department_notification(
            transfer_id=history.pk,
        )
    )

    assert created is False
    assert repeated.pk == original.pk

    assert department_notifications(ticket).count() == 1


def test_multiple_transfers_notify_each_destination(
    transfer_data,
):
    data = transfer_data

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
        department_notifications(ticket)
        .order_by("pk")
    )

    assert len(notifications) == 3

    assert [
        item.recipient
        for item in notifications
    ] == [
        "1c@example.com",
        "it@example.com",
        "1c@example.com",
    ]

    assert len({
        item.deduplication_key
        for item in notifications
    }) == 3

    assert "Первая переадресация" in notifications[0].body
    assert "Вторая переадресация" in notifications[1].body
    assert "Третья переадресация" in notifications[2].body

    assert author_notifications(ticket).count() == 3

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 7

def test_department_notification_uses_specific_history(
    transfer_data,
):
    data = transfer_data

    ticket = perform_transfer(
        data,
        destination=data["target"],
        reason="Первоначальная передача",
    )

    first_history = (
        TicketDepartmentTransferHistory.objects
        .get(ticket=ticket)
    )

    first_notification = (
        department_notifications(ticket).get()
    )

    perform_transfer(
        data,
        destination=data["source"],
        reason="Возврат в отдел ИТ",
    )

    # Удаление выполняется только в рамках теста.
    # Проверяем формирование уведомления
    # для предыдущего события истории.
    first_notification.delete()

    notification, created = (
        enqueue_ticket_transferred_department_notification(
            transfer_id=first_history.pk,
        )
    )

    assert created is True
    assert notification.recipient == "1c@example.com"

    assert (
        f"Новое подразделение: {data['target'].name}"
        in notification.body
    )

    assert "Первоначальная передача" in notification.body
    assert "Возврат в отдел ИТ" not in notification.body


def test_department_notification_is_snapshot(
    transfer_data,
):
    data = transfer_data

    ticket = perform_transfer(data)

    notification = department_notifications(ticket).get()

    original_recipient = notification.recipient
    original_subject = notification.subject
    original_body = notification.body

    Department.objects.filter(
        pk=data["target"].pk,
    ).update(
        notification_email="changed@example.com",
        name="Новое название отдела",
    )

    Ticket.objects.filter(
        pk=ticket.pk,
    ).update(
        title="Изменённое название заявки",
    )

    history = TicketDepartmentTransferHistory.objects.get(
        ticket=ticket,
    )

    repeated, created = (
        enqueue_ticket_transferred_department_notification(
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
def test_invalid_department_email_does_not_block_transfer(
    transfer_data,
    email,
    mailoutbox,
):
    data = transfer_data

    Department.objects.filter(
        pk=data["target"].pk,
    ).update(
        notification_email=email,
    )

    ticket = perform_transfer(data)

    ticket.refresh_from_db()

    assert ticket.department_id == data["target"].pk
    assert ticket.status == Ticket.Status.CREATED

    department_notification = (
        department_notifications(ticket).get()
    )

    assert (
        department_notification.status
        == EmailNotification.Status.SKIPPED
    )

    assert department_notification.recipient == ""
    assert department_notification.last_error
    assert department_notification.attempts == 0
    assert department_notification.next_attempt_at is None

    # Проблема с email отдела не должна мешать
    # уведомлению автора заявки.
    author_notification = author_notifications(ticket).get()

    assert (
        author_notification.status
        == EmailNotification.Status.PENDING
    )

    assert len(mailoutbox) == 0


def test_department_notification_normalizes_email(
    transfer_data,
):
    data = transfer_data

    Department.objects.filter(
        pk=data["target"].pk,
    ).update(
        notification_email="  1c@example.com  ",
    )

    ticket = perform_transfer(data)

    notification = department_notifications(ticket).get()

    assert notification.recipient == "1c@example.com"

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )


def test_same_recipient_gets_two_distinct_notifications(
    transfer_data,
):
    data = transfer_data

    Department.objects.filter(
        pk=data["target"].pk,
    ).update(
        notification_email=data["author"].email,
    )

    ticket = perform_transfer(data)

    author_notification = author_notifications(ticket).get()

    department_notification = (
        department_notifications(ticket).get()
    )

    assert (
        author_notification.recipient
        == department_notification.recipient
    )

    assert author_notification.pk != department_notification.pk

    assert (
        author_notification.deduplication_key
        != department_notification.deduplication_key
    )

    assert (
        author_notification.subject
        != department_notification.subject
    )


def test_invalid_author_email_does_not_block_department_notification(
    transfer_data,
):
    data = transfer_data

    author_model = type(data["author"])

    author_model.objects.filter(
        pk=data["author"].pk,
    ).update(
        email="invalid-email",
    )

    ticket = perform_transfer(data)

    author_notification = author_notifications(ticket).get()

    department_notification = (
        department_notifications(ticket).get()
    )

    assert (
        author_notification.status
        == EmailNotification.Status.SKIPPED
    )

    assert (
        department_notification.status
        == EmailNotification.Status.PENDING
    )

    assert department_notification.recipient == "1c@example.com"


def test_forbidden_transfer_does_not_notify_department(
    transfer_data,
):
    data = transfer_data

    with pytest.raises(PermissionDenied):
        perform_transfer(
            data,
            actor=data["author"],
        )

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department_id == data["source"].pk

    assert not department_notifications(ticket).exists()
    assert not author_notifications(ticket).exists()

    assert not (
        TicketDepartmentTransferHistory.objects
        .filter(ticket=ticket)
        .exists()
    )

def test_department_notification_failure_rolls_back_everything(
    transfer_data,
    monkeypatch,
):
    data = transfer_data

    original_enqueue = (
        ticket_services
        .enqueue_ticket_transferred_department_notification
    )

    def broken_enqueue(*, transfer_id):
        original_enqueue(
            transfer_id=transfer_id,
        )

        raise RuntimeError(
            "Simulated department notification failure",
        )

    monkeypatch.setattr(
        ticket_services,
        "enqueue_ticket_transferred_department_notification",
        broken_enqueue,
    )

    with pytest.raises(
        RuntimeError,
        match="Simulated department notification failure",
    ):
        perform_transfer(data)

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department_id == data["source"].pk
    assert ticket.status == Ticket.Status.CREATED

    assert not department_notifications(ticket).exists()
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

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 1


def test_outer_transaction_rolls_back_both_notifications(
    transfer_data,
):
    data = transfer_data

    with pytest.raises(
        RuntimeError,
        match="Rollback outer transaction",
    ):
        with transaction.atomic():
            ticket = perform_transfer(data)

            assert department_notifications(ticket).exists()
            assert author_notifications(ticket).exists()

            raise RuntimeError(
                "Rollback outer transaction",
            )

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department_id == data["source"].pk

    assert not department_notifications(ticket).exists()
    assert not author_notifications(ticket).exists()

    assert not (
        TicketDepartmentTransferHistory.objects
        .filter(ticket=ticket)
        .exists()
    )

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 1


