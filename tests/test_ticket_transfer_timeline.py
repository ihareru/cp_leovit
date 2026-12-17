from datetime import timedelta

import pytest

from django.contrib.auth.models import Permission
from django.urls import reverse
from django.utils import timezone
from django.utils.html import escape

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.models import (
    Ticket,
    TicketActionHistory,
    TicketAttachment,
    TicketDueDateHistory,
    TicketDepartmentTransferHistory,
)

from apps.tickets.services import (
    assign_ticket,
    get_ticket_transfer_revision,
    transfer_ticket,
)

from apps.tickets.timeline import get_ticket_timeline


pytestmark = pytest.mark.django_db


@pytest.fixture
def timeline_data(django_user_model):
    old_department = Department.objects.create(
        name="ИТ",
        code="transfer_timeline_it",
        notification_email="it@example.com",
    )

    new_department = Department.objects.create(
        name="1С",
        code="transfer_timeline_1c",
        notification_email="1c@example.com",
    )

    users = {}

    for name in (
        "author",
        "old_manager",
        "old_executor",
        "new_manager",
        "new_executor",
        "observer",
    ):
        users[name] = (
            django_user_model.objects.create_user(
                username=f"transfer_timeline_{name}",
                email=f"timeline_{name}@example.com",
            )
        )

    users["old_manager"].first_name = "Иван"
    users["old_manager"].last_name = "Иванов"

    users["old_manager"].save(
        update_fields=[
            "first_name",
            "last_name",
        ],
    )

    users["old_executor"].first_name = "Пётр"
    users["old_executor"].last_name = "Петров"

    users["old_executor"].save(
        update_fields=[
            "first_name",
            "last_name",
        ],
    )

    admin = (
        django_user_model.objects.create_superuser(
            username="transfer_timeline_admin",
            email="transfer_timeline_admin@example.com",
            password="AdminPassword123!",
        )
    )

    for user, department, role in (
        (
            users["old_manager"],
            old_department,
            DepartmentMembership.Role.MANAGER,
        ),
        (
            users["old_executor"],
            old_department,
            DepartmentMembership.Role.EXECUTOR,
        ),
        (
            users["new_manager"],
            new_department,
            DepartmentMembership.Role.MANAGER,
        ),
        (
            users["new_executor"],
            new_department,
            DepartmentMembership.Role.EXECUTOR,
        ),
    ):
        DepartmentMembership.objects.create(
            user=user,
            department=department,
            role=role,
        )

    permission = Permission.objects.get(
        content_type__app_label="tickets",
        codename="view_all_tickets",
    )

    users["observer"].user_permissions.add(
        permission,
    )

    ticket = Ticket.objects.create(
        author=users["author"],
        department=old_department,
        title="Ошибка в программе 1С",
        description="Не проводится документ.",
        requested_due_date=(
            timezone.localdate()
            + timedelta(days=7)
        ),
    )

    return {
        **users,
        "admin": admin,
        "ticket": ticket,
        "old_department": old_department,
        "new_department": new_department,
    }


def perform_transfer(
    data,
    *,
    actor=None,
    destination=None,
    reason="Вопрос относится к работе в 1С.",
):
    ticket = data["ticket"]

    ticket.refresh_from_db()

    return transfer_ticket(
        ticket_id=ticket.pk,

        new_department_id=(
            destination or data["new_department"]
        ).pk,

        actor=(
            actor or data["old_manager"]
        ),

        reason=reason,

        expected_department_id=(
            ticket.department_id
        ),

        expected_updated_at=(
            ticket.updated_at
        ),

        expected_transfer_revision=(
            get_ticket_transfer_revision(ticket.pk)
        ),
    )


def get_transfer_events(ticket):
    return [
        event
        for event in get_ticket_timeline(ticket)
        if event.kind == "department_transfer"
    ]


def test_no_transfer_event_for_new_ticket(
    timeline_data,
):
    ticket = timeline_data["ticket"]

    events = get_ticket_timeline(ticket)

    assert len(events) == 1
    assert events[0].kind == "created"

    assert get_transfer_events(ticket) == []


def test_created_ticket_transfer_event(
    timeline_data,
):
    data = timeline_data

    ticket = perform_transfer(data)

    events = get_transfer_events(ticket)

    assert len(events) == 1

    event = events[0]

    assert event.title == "Заявка переадресована"

    assert (
        event.old_department
        == data["old_department"]
    )

    assert (
        event.new_department
        == data["new_department"]
    )

    assert event.old_status_label == "Создана"
    assert event.new_status_label == "Создана"

    assert event.old_assignee is None
    assert event.new_assignee is None

    assert event.actor == data["old_manager"]

    assert event.comment == (
        "Вопрос относится к работе в 1С."
    )

    history = (
        ticket.department_transfer_history.get()
    )

    assert event.occurred_at == history.created_at


def test_in_progress_transfer_event(
    timeline_data,
):
    data = timeline_data

    assign_ticket(
        ticket_id=data["ticket"].pk,
        assignee=data["old_executor"],
        actor=data["old_manager"],
    )

    ticket = perform_transfer(data)

    event = get_transfer_events(ticket)[0]

    assert event.old_status_label == "В работе"
    assert event.new_status_label == "Создана"

    assert (
        event.old_assignee
        == data["old_executor"]
    )

    assert event.new_assignee is None


def test_multiple_transfers_preserve_departments(
    timeline_data,
):
    data = timeline_data

    perform_transfer(data)

    ticket = perform_transfer(
        data,
        actor=data["new_manager"],
        destination=data["old_department"],
        reason="Возврат заявки в отдел ИТ.",
    )

    events = get_transfer_events(ticket)

    assert len(events) == 2

    assert (
        events[0].old_department
        == data["new_department"]
    )

    assert (
        events[0].new_department
        == data["old_department"]
    )

    assert (
        events[1].old_department
        == data["old_department"]
    )

    assert (
        events[1].new_department
        == data["new_department"]
    )

    assert events[0].comment == (
        "Возврат заявки в отдел ИТ."
    )

    assert events[1].comment == (
        "Вопрос относится к работе в 1С."
    )


def test_transfer_sorted_with_other_history_events(
    timeline_data,
):
    data = timeline_data

    ticket = data["ticket"]

    base_time = ticket.created_at

    TicketActionHistory.objects.create(
        ticket=ticket,
        action=TicketActionHistory.Action.TAKEN,
        actor=data["old_executor"],
        new_assignee=data["old_executor"],
        created_at=(
            base_time + timedelta(seconds=1)
        ),
    )

    due_date_change = (
        TicketDueDateHistory.objects.create(
            ticket=ticket,
            old_due_date=ticket.due_date,
            new_due_date=(
                ticket.due_date
                + timedelta(days=2)
            ),
            changed_by=data["old_manager"],
            reason="Дополнительные работы.",
        )
    )

    TicketDueDateHistory.objects.filter(
        pk=due_date_change.pk,
    ).update(
        changed_at=(
            base_time + timedelta(seconds=2)
        ),
    )

    TicketDepartmentTransferHistory.objects.create(
        ticket=ticket,
        old_department=data["old_department"],
        new_department=data["new_department"],
        old_status=Ticket.Status.IN_PROGRESS,
        old_assignee=data["old_executor"],
        transferred_by=data["old_manager"],
        reason="Переадресация в 1С.",
        created_at=(
            base_time + timedelta(seconds=3)
        ),
    )

    TicketAttachment.objects.create(
        ticket=ticket,
        uploaded_by=data["author"],
        file="tickets/timeline-test.txt",
        original_name="timeline-test.txt",
        size=100,
        deleted_at=(
            base_time + timedelta(seconds=4)
        ),
        deleted_by=data["author"],
    )

    events = get_ticket_timeline(ticket)

    assert [
        event.kind
        for event in events
    ] == [
        "attachment_deleted",
        "department_transfer",
        "due_date",
        "action",
        "created",
    ]


def test_transfers_with_same_timestamp_are_ordered(
    timeline_data,
):
    data = timeline_data

    perform_transfer(data)

    ticket = perform_transfer(
        data,
        actor=data["new_manager"],
        destination=data["old_department"],
        reason="Вторая переадресация.",
    )

    TicketDepartmentTransferHistory.objects.filter(
        ticket=ticket,
    ).update(
        created_at=timezone.now(),
    )

    events = get_transfer_events(ticket)

    assert len(events) == 2

    assert events[0].comment == (
        "Вторая переадресация."
    )

    assert events[1].comment == (
        "Вопрос относится к работе в 1С."
    )


def test_other_ticket_transfer_not_included(
    timeline_data,
):
    data = timeline_data

    ticket = perform_transfer(data)

    other_ticket = Ticket.objects.create(
        author=data["author"],
        department=data["old_department"],
        title="Другая заявка",
        description="Описание другой заявки.",
    )

    TicketDepartmentTransferHistory.objects.create(
        ticket=other_ticket,
        old_department=data["old_department"],
        new_department=data["new_department"],
        old_status=Ticket.Status.CREATED,
        transferred_by=data["old_manager"],
        reason="Переадресация другой заявки.",
    )

    events = get_transfer_events(ticket)

    assert len(events) == 1

    assert events[0].comment == (
        "Вопрос относится к работе в 1С."
    )


def test_author_sees_transfer_details(
    client,
    timeline_data,
):
    data = timeline_data

    ticket = perform_transfer(data)

    client.force_login(data["author"])

    response = client.get(
        reverse(
            "tickets:detail",
            args=[ticket.number],
        ),
    )

    assert response.status_code == 200

    content = response.content.decode("utf-8")

    assert "Заявка переадресована" in content

    assert "Причина переадресации:" in content

    assert (
        "Вопрос относится к работе в 1С."
        in content
    )

    assert (
        data["old_manager"].get_full_name()
        in content
    )

    assert "Не назначался" in content

    events = [
        event
        for event in response.context["timeline"]
        if event.kind == "department_transfer"
    ]

    assert len(events) == 1

    assert (
        events[0].old_department
        == data["old_department"]
    )

    assert (
        events[0].new_department
        == data["new_department"]
    )


def test_previous_assignee_visible_in_history(
    client,
    timeline_data,
):
    data = timeline_data

    assign_ticket(
        ticket_id=data["ticket"].pk,
        assignee=data["old_executor"],
        actor=data["old_manager"],
    )

    ticket = perform_transfer(data)

    client.force_login(data["author"])

    response = client.get(
        reverse(
            "tickets:detail",
            args=[ticket.number],
        ),
    )

    assert response.status_code == 200

    content = response.content.decode("utf-8")

    assert "Предыдущий исполнитель:" in content

    assert (
        data["old_executor"].get_full_name()
        in content
    )

    assert "Новый исполнитель:" in content
    assert "Не назначен" in content


@pytest.mark.parametrize(
    "role",
    [
        "new_manager",
        "new_executor",
        "observer",
        "admin",
    ],
)
def test_transfer_history_visible_to_authorized_users(
    client,
    timeline_data,
    role,
):
    data = timeline_data

    ticket = perform_transfer(data)

    client.force_login(data[role])

    response = client.get(
        reverse(
            "tickets:detail",
            args=[ticket.number],
        ),
    )

    assert response.status_code == 200

    assert (
        "Заявка переадресована"
        in response.content.decode("utf-8")
    )

    assert (
        "Вопрос относится к работе в 1С."
        in response.content.decode("utf-8")
    )


@pytest.mark.parametrize(
    "role",
    [
        "old_manager",
        "old_executor",
    ],
)
def test_previous_department_cannot_view_history(
    client,
    timeline_data,
    role,
):
    data = timeline_data

    ticket = perform_transfer(data)

    client.force_login(data[role])

    response = client.get(
        reverse(
            "tickets:detail",
            args=[ticket.number],
        ),
    )

    assert response.status_code == 404

    assert (
        "Вопрос относится к работе в 1С."
        not in response.content.decode("utf-8")
    )


def test_transfer_reason_is_html_escaped(
    client,
    timeline_data,
):
    data = timeline_data

    reason = '<script>alert("transfer")</script>'

    ticket = perform_transfer(
        data,
        reason=reason,
    )

    client.force_login(data["author"])

    response = client.get(
        reverse(
            "tickets:detail",
            args=[ticket.number],
        ),
    )

    assert response.status_code == 200

    content = response.content.decode("utf-8")

    assert reason not in content
    assert str(escape(reason)) in content
