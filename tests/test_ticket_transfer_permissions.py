from datetime import timedelta

import pytest

from django.contrib.auth.models import (
    AnonymousUser,
    Permission,
)
from django.http import Http404
from django.utils import timezone

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.models import (
    Ticket,
    TicketAttachment,
)

from apps.tickets.permissions import (
    can_transfer_ticket,
    can_view_ticket,
    can_comment_ticket,
    can_upload_ticket_attachment,
    can_delete_ticket_attachment,
)

from apps.tickets.selectors import (
    get_visible_tickets,
    get_visible_ticket_or_404,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def make_user(django_user_model):
    def factory(username, **kwargs):
        return django_user_model.objects.create_user(
            username=username,
            email=f"{username}@example.com",
            **kwargs,
        )

    return factory


@pytest.fixture
def admin_user(django_user_model):
    return django_user_model.objects.create_superuser(
        username="transfer_admin",
        email="transfer_admin@example.com",
        password="AdminPassword123!",
    )


@pytest.fixture
def departments():
    it = Department.objects.create(
        name="ИТ",
        code="transfer_permissions_it",
        notification_email="it@example.com",
    )

    one_c = Department.objects.create(
        name="1С",
        code="transfer_permissions_1c",
        notification_email="1c@example.com",
    )

    return it, one_c


@pytest.fixture
def ticket(make_user, departments):
    author = make_user("transfer_author")

    it, _ = departments

    return Ticket.objects.create(
        author=author,
        department=it,
        title="Ошибка в программе 1С",
        description="Не проводится документ.",
        requested_due_date=(
            timezone.localdate()
            + timedelta(days=7)
        ),
    )


def add_role(
    user,
    department,
    role,
    *,
    is_active=True,
):
    return DepartmentMembership.objects.create(
        user=user,
        department=department,
        role=role,
        is_active=is_active,
    )


def add_observer_permission(user):
    permission = Permission.objects.get(
        content_type__app_label="tickets",
        codename="view_all_tickets",
    )

    user.user_permissions.add(permission)


def simulate_transfer(ticket, department):
    """
    Имитирует смену отдела только в тестах.

    Полноценный сервис переадресации будет
    реализован на следующем этапе.
    """
    Ticket.objects.filter(
        pk=ticket.pk,
    ).update(
        department=department,
        status=Ticket.Status.CREATED,
        assignee=None,
        assigned_at=None,
    )

    ticket.refresh_from_db()


@pytest.mark.parametrize(
    "status",
    [
        Ticket.Status.CREATED,
        Ticket.Status.IN_PROGRESS,
    ],
)
def test_manager_can_transfer_open_ticket(
    ticket,
    make_user,
    status,
):
    manager = make_user("transfer_manager")

    add_role(
        manager,
        ticket.department,
        DepartmentMembership.Role.MANAGER,
    )

    ticket.status = status

    assert can_transfer_ticket(
        manager,
        ticket,
    )


@pytest.mark.parametrize(
    "status",
    [
        Ticket.Status.CREATED,
        Ticket.Status.IN_PROGRESS,
    ],
)
def test_admin_can_transfer_open_ticket(
    ticket,
    departments,
    admin_user,
    status,
):
    for department in departments:
        ticket.department = department
        ticket.status = status

        assert can_transfer_ticket(
            admin_user,
            ticket,
        )


@pytest.mark.parametrize(
    "status",
    [
        Ticket.Status.COMPLETED,
        Ticket.Status.REJECTED,
    ],
)
@pytest.mark.parametrize(
    "role",
    [
        "manager",
        "admin",
    ],
)
def test_closed_ticket_cannot_be_transferred(
    ticket,
    make_user,
    admin_user,
    status,
    role,
):
    if role == "admin":
        actor = admin_user

    else:
        actor = make_user("transfer_manager")

        add_role(
            actor,
            ticket.department,
            DepartmentMembership.Role.MANAGER,
        )

    ticket.status = status

    assert not can_transfer_ticket(
        actor,
        ticket,
    )


@pytest.mark.parametrize(
    "role",
    [
        "author",
        "executor",
        "member",
        "other_manager",
        "observer",
        "staff",
        "outsider",
    ],
)
def test_user_without_management_rights_cannot_transfer(
    ticket,
    departments,
    make_user,
    role,
):
    it, one_c = departments

    if role == "author":
        actor = ticket.author

    else:
        actor = make_user(
            f"transfer_{role}",
            is_staff=(role == "staff"),
        )

    if role == "executor":
        add_role(
            actor,
            it,
            DepartmentMembership.Role.EXECUTOR,
        )

        ticket.assignee = actor
        ticket.status = Ticket.Status.IN_PROGRESS

    elif role == "member":
        add_role(
            actor,
            it,
            DepartmentMembership.Role.MEMBER,
        )

    elif role == "other_manager":
        add_role(
            actor,
            one_c,
            DepartmentMembership.Role.MANAGER,
        )

    elif role == "observer":
        add_observer_permission(actor)

    assert not can_transfer_ticket(
        actor,
        ticket,
    )


@pytest.mark.parametrize(
    "role",
    [
        "manager",
        "admin",
    ],
)
def test_inactive_user_cannot_transfer(
    ticket,
    make_user,
    admin_user,
    role,
):
    if role == "admin":
        actor = admin_user

    else:
        actor = make_user("transfer_manager")

        add_role(
            actor,
            ticket.department,
            DepartmentMembership.Role.MANAGER,
        )

    actor.is_active = False
    actor.save(update_fields=["is_active"])

    assert not can_transfer_ticket(
        actor,
        ticket,
    )


def test_inactive_membership_cannot_transfer(
    ticket,
    make_user,
):
    manager = make_user("transfer_manager")

    add_role(
        manager,
        ticket.department,
        DepartmentMembership.Role.MANAGER,
        is_active=False,
    )

    assert not can_transfer_ticket(
        manager,
        ticket,
    )


def test_inactive_department_manager_cannot_transfer(
    ticket,
    make_user,
):
    manager = make_user("transfer_manager")

    department = ticket.department

    add_role(
        manager,
        department,
        DepartmentMembership.Role.MANAGER,
    )

    department.is_active = False
    department.save(update_fields=["is_active"])

    assert not can_transfer_ticket(
        manager,
        ticket,
    )


def test_admin_can_transfer_from_inactive_department(
    ticket,
    admin_user,
):
    department = ticket.department

    department.is_active = False
    department.save(update_fields=["is_active"])

    assert can_transfer_ticket(
        admin_user,
        ticket,
    )


def test_anonymous_cannot_transfer(ticket):
    assert not can_transfer_ticket(
        AnonymousUser(),
        ticket,
    )


def test_author_with_manager_role_can_transfer(ticket):
    add_role(
        ticket.author,
        ticket.department,
        DepartmentMembership.Role.MANAGER,
    )

    assert can_transfer_ticket(
        ticket.author,
        ticket,
    )


def test_transfer_changes_visibility_and_permissions(
    ticket,
    departments,
    make_user,
    admin_user,
):
    it, one_c = departments

    old_manager = make_user("old_manager")
    old_executor = make_user("old_executor")

    new_manager = make_user("new_manager")
    new_executor = make_user("new_executor")

    observer = make_user("transfer_observer")

    add_role(
        old_manager,
        it,
        DepartmentMembership.Role.MANAGER,
    )

    add_role(
        old_executor,
        it,
        DepartmentMembership.Role.EXECUTOR,
    )

    add_role(
        new_manager,
        one_c,
        DepartmentMembership.Role.MANAGER,
    )

    add_role(
        new_executor,
        one_c,
        DepartmentMembership.Role.EXECUTOR,
    )

    add_observer_permission(observer)

    # До переадресации.
    assert can_view_ticket(old_manager, ticket)
    assert can_view_ticket(old_executor, ticket)

    assert not can_view_ticket(new_manager, ticket)
    assert not can_view_ticket(new_executor, ticket)

    assert can_transfer_ticket(
        old_manager,
        ticket,
    )

    assert not can_transfer_ticket(
        new_manager,
        ticket,
    )

    # Имитируем переадресацию.
    simulate_transfer(ticket, one_c)

    # Предыдущий отдел теряет доступ.
    for user in [old_manager, old_executor]:
        assert not can_view_ticket(user, ticket)

        assert not get_visible_tickets(user).filter(
            pk=ticket.pk,
        ).exists()

        assert not can_comment_ticket(user, ticket)

        assert not can_upload_ticket_attachment(
            user,
            ticket,
        )

        assert not can_transfer_ticket(
            user,
            ticket,
        )

        with pytest.raises(Http404):
            get_visible_ticket_or_404(
                user,
                ticket.number,
            )

    # Новый отдел и пользователи с независимыми
    # правами получают или сохраняют доступ.
    for user in [
        new_manager,
        new_executor,
        ticket.author,
        observer,
        admin_user,
    ]:
        assert can_view_ticket(user, ticket)

        assert get_visible_tickets(user).filter(
            pk=ticket.pk,
        ).exists()

        assert (
            get_visible_ticket_or_404(
                user,
                ticket.number,
            )
            == ticket
        )

    assert can_transfer_ticket(
        new_manager,
        ticket,
    )

    assert not can_transfer_ticket(
        new_executor,
        ticket,
    )

    assert not can_transfer_ticket(
        observer,
        ticket,
    )

    assert can_transfer_ticket(
        admin_user,
        ticket,
    )


def test_manager_of_both_departments_keeps_access(
    ticket,
    departments,
    make_user,
):
    it, one_c = departments

    manager = make_user("both_departments_manager")

    add_role(
        manager,
        it,
        DepartmentMembership.Role.MANAGER,
    )

    add_role(
        manager,
        one_c,
        DepartmentMembership.Role.MANAGER,
    )

    assert can_transfer_ticket(manager, ticket)

    simulate_transfer(ticket, one_c)

    assert can_view_ticket(manager, ticket)
    assert can_transfer_ticket(manager, ticket)


def test_previous_uploader_loses_attachment_deletion_permission(
    ticket,
    departments,
    make_user,
):
    it, one_c = departments

    executor = make_user("old_executor")

    add_role(
        executor,
        it,
        DepartmentMembership.Role.EXECUTOR,
    )

    attachment = TicketAttachment(
        ticket=ticket,
        uploaded_by=executor,
    )

    assert can_delete_ticket_attachment(
        executor,
        attachment,
    )

    simulate_transfer(ticket, one_c)

    assert not can_delete_ticket_attachment(
        executor,
        attachment,
    )


def test_author_keeps_attachment_delete_permission(
    ticket,
    departments,
):
    _, one_c = departments

    attachment = TicketAttachment(
        ticket=ticket,
        uploaded_by=ticket.author,
    )

    simulate_transfer(ticket, one_c)

    assert can_delete_ticket_attachment(
        ticket.author,
        attachment,
    )


def test_new_manager_can_delete_existing_attachment(
    ticket,
    departments,
    make_user,
):
    _, one_c = departments

    manager = make_user("new_manager")

    add_role(
        manager,
        one_c,
        DepartmentMembership.Role.MANAGER,
    )

    attachment = TicketAttachment(
        ticket=ticket,
        uploaded_by=ticket.author,
    )

    assert not can_delete_ticket_attachment(
        manager,
        attachment,
    )

    simulate_transfer(ticket, one_c)

    assert can_delete_ticket_attachment(
        manager,
        attachment,
    )


def test_observer_cannot_delete_other_users_attachment(
    ticket,
    make_user,
):
    observer = make_user("transfer_observer")

    add_observer_permission(observer)

    attachment = TicketAttachment(
        ticket=ticket,
        uploaded_by=ticket.author,
    )

    assert can_view_ticket(observer, ticket)

    assert not can_delete_ticket_attachment(
        observer,
        attachment,
    )
