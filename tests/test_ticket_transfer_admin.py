import pytest

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.test import RequestFactory
from django.urls import reverse

from apps.organization.models import Department

from apps.tickets.admin import (
    TicketAdmin,
    TicketDepartmentTransferHistoryAdmin,
    TicketDepartmentTransferHistoryInline,
)

from apps.tickets.models import (
    Ticket,
    TicketDepartmentTransferHistory,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def superuser(django_user_model):
    return django_user_model.objects.create_superuser(
        username="transfer_admin",
        email="transfer_admin@example.com",
        password="AdminPassword123!",
    )


@pytest.fixture
def staff_user(django_user_model):
    user = django_user_model.objects.create_user(
        username="transfer_staff",
        email="transfer_staff@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    permissions = Permission.objects.filter(
        content_type__app_label="tickets",
        content_type__model=(
            "ticketdepartmenttransferhistory"
        ),
    )

    user.user_permissions.add(*permissions)

    return user


@pytest.fixture
def history(superuser):
    old_department = Department.objects.create(
        name="ИТ",
        code="transfer_admin_it",
        notification_email="it@example.com",
    )

    new_department = Department.objects.create(
        name="1С",
        code="transfer_admin_1c",
        notification_email="1c@example.com",
    )

    ticket = Ticket.objects.create(
        author=superuser,
        department=old_department,
        title="Проверка переадресации",
        description="Проверка истории в Django Admin.",
    )

    return TicketDepartmentTransferHistory.objects.create(
        ticket=ticket,
        old_department=old_department,
        new_department=new_department,
        old_status=Ticket.Status.CREATED,
        transferred_by=superuser,
        reason="Вопрос относится к 1С.",
    )


@pytest.fixture
def model_admin():
    return TicketDepartmentTransferHistoryAdmin(
        TicketDepartmentTransferHistory,
        admin.site,
    )


def test_history_registered_in_admin():
    assert admin.site.is_registered(
        TicketDepartmentTransferHistory,
    )


def test_superuser_can_view_history_list(
    client,
    superuser,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "tickets_ticketdepartmenttransferhistory_changelist"
        ),
    )

    assert response.status_code == 200


def test_superuser_can_view_history_detail(
    client,
    superuser,
    history,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "tickets_ticketdepartmenttransferhistory_change",
            args=[history.pk],
        ),
    )

    assert response.status_code == 200

    assert (
        history.reason
        in response.content.decode("utf-8")
    )


def test_superuser_cannot_add_history(
    client,
    superuser,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "tickets_ticketdepartmenttransferhistory_add"
        ),
    )

    assert response.status_code == 403


def test_superuser_cannot_change_history(
    client,
    superuser,
    history,
):
    client.force_login(superuser)

    old_reason = history.reason

    response = client.post(
        reverse(
            "admin:"
            "tickets_ticketdepartmenttransferhistory_change",
            args=[history.pk],
        ),
        {
            "reason": "Изменённая причина",
        },
    )

    assert response.status_code == 403

    history.refresh_from_db()

    assert history.reason == old_reason


def test_superuser_cannot_delete_history(
    client,
    superuser,
    history,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "tickets_ticketdepartmenttransferhistory_delete",
            args=[history.pk],
        ),
    )

    assert response.status_code == 403


def test_staff_cannot_view_history_list(
    client,
    staff_user,
):
    client.force_login(staff_user)

    response = client.get(
        reverse(
            "admin:"
            "tickets_ticketdepartmenttransferhistory_changelist"
        ),
    )

    assert response.status_code == 403


def test_staff_cannot_view_history_detail(
    client,
    staff_user,
    history,
):
    client.force_login(staff_user)

    response = client.get(
        reverse(
            "admin:"
            "tickets_ticketdepartmenttransferhistory_change",
            args=[history.pk],
        ),
    )

    assert response.status_code == 403


def test_history_admin_fields_are_readonly(
    model_admin,
):
    field_names = {
        field.name
        for field in
        TicketDepartmentTransferHistory._meta.fields
    }

    assert field_names.issubset(
        set(model_admin.readonly_fields),
    )


def test_history_admin_has_no_actions(
    model_admin,
    superuser,
):
    request = RequestFactory().get("/admin/")

    request.user = superuser

    assert model_admin.get_actions(request) == {}


def test_ticket_department_readonly_when_editing(
    superuser,
    history,
):
    ticket_admin = TicketAdmin(
        Ticket,
        admin.site,
    )

    request = RequestFactory().get("/admin/")
    request.user = superuser

    readonly_fields = ticket_admin.get_readonly_fields(
        request,
        obj=history.ticket,
    )

    assert "department" in readonly_fields


def test_ticket_department_editable_when_creating(
    superuser,
):
    ticket_admin = TicketAdmin(
        Ticket,
        admin.site,
    )

    request = RequestFactory().get("/admin/")
    request.user = superuser

    readonly_fields = ticket_admin.get_readonly_fields(
        request,
        obj=None,
    )

    assert "department" not in readonly_fields


def test_ticket_change_form_excludes_department(
    superuser,
    history,
):
    ticket_admin = TicketAdmin(
        Ticket,
        admin.site,
    )

    request = RequestFactory().get("/admin/")
    request.user = superuser

    form_class = ticket_admin.get_form(
        request,
        obj=history.ticket,
    )

    assert "department" not in form_class.base_fields


def test_ticket_admin_contains_transfer_history():
    assert (
        TicketDepartmentTransferHistoryInline
        in TicketAdmin.inlines
    )


def test_history_inline_is_readonly(
    superuser,
    history,
):
    inline = TicketDepartmentTransferHistoryInline(
        Ticket,
        admin.site,
    )

    request = RequestFactory().get("/admin/")
    request.user = superuser

    assert inline.has_view_permission(
        request,
        history.ticket,
    )

    assert not inline.has_add_permission(
        request,
        history.ticket,
    )

    assert not inline.has_change_permission(
        request,
        history.ticket,
    )

    assert not inline.has_delete_permission(
        request,
        history.ticket,
    )


def test_history_visible_inside_ticket_admin(
    client,
    superuser,
    history,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:tickets_ticket_change",
            args=[history.ticket.pk],
        ),
    )

    assert response.status_code == 200

    assert (
        history.reason
        in response.content.decode("utf-8")
    )
