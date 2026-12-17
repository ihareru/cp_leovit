from datetime import timedelta

import pytest

from django.contrib.auth.models import Permission
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import (
    SimpleUploadedFile,
)
from django.test import Client
from django.urls import reverse
from django.utils import timezone

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.models import Ticket

from apps.tickets.services import assign_ticket

from apps.tickets.transfer_forms import (
    TicketTransferForm,
)

pytestmark = pytest.mark.django_db

@pytest.fixture
def http_data(django_user_model):
    old_department = Department.objects.create(
        name="ИТ",
        code="transfer_http_it",
        notification_email="it@example.com",
    )

    new_department = Department.objects.create(
        name="1С",
        code="transfer_http_1c",
        notification_email="1c@example.com",
    )

    inactive_department = Department.objects.create(
        name="Архивный отдел",
        code="transfer_http_inactive",
        is_active=False,
    )

    users = {}

    for name in (
        "author",
        "manager",
        "executor",
        "new_manager",
        "observer",
        "outsider",
    ):
        users[name] = (
            django_user_model.objects.create_user(
                username=f"transfer_http_{name}",
                email=f"transfer_http_{name}@example.com",
            )
        )

    admin = (
        django_user_model.objects.create_superuser(
            username="transfer_http_admin",
            email="transfer_http_admin@example.com",
            password="AdminPassword123!",
        )
    )

    for user, department, role in (
        (
            users["manager"],
            old_department,
            DepartmentMembership.Role.MANAGER,
        ),
        (
            users["executor"],
            old_department,
            DepartmentMembership.Role.EXECUTOR,
        ),
        (
            users["new_manager"],
            new_department,
            DepartmentMembership.Role.MANAGER,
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
        "inactive_department": inactive_department,

        "detail_url": reverse(
            "tickets:detail",
            args=[ticket.number],
        ),

        "transfer_url": reverse(
            "tickets:transfer",
            args=[ticket.number],
        ),

        "list_url": reverse("tickets:list"),
    }

def make_post_data(data, **overrides):
    form = TicketTransferForm(
        ticket=data["ticket"],
        prefix="transfer",
    )

    values = {
        "new_department": (
            data["new_department"].pk
        ),
        "reason": "Вопрос относится к работе в 1С.",
        "expected_department_id": (
            form.initial["expected_department_id"]
        ),
        "expected_updated_at": (
            form.initial["expected_updated_at"]
        ),
        "expected_transfer_revision": (
            form.initial["expected_transfer_revision"]
        ),
        **overrides,
    }

    return {
        form.add_prefix(field): value
        for field, value in values.items()
    }

@pytest.mark.parametrize(
    "status",
    [
        Ticket.Status.CREATED,
        Ticket.Status.IN_PROGRESS,
    ],
)
def test_manager_sees_transfer_form(
    client,
    http_data,
    status,
):
    data = http_data

    if status == Ticket.Status.IN_PROGRESS:
        assign_ticket(
            ticket_id=data["ticket"].pk,
            assignee=data["executor"],
            actor=data["manager"],
        )

    client.force_login(data["manager"])

    response = client.get(
        data["detail_url"],
    )

    assert response.status_code == 200
    assert response.context["can_transfer"] is True

    assert (
        response.context["transfer_form"]
        is not None
    )

    content = response.content.decode("utf-8")

    assert "Переадресовать заявку" in content

    assert (
        f'action="{data["transfer_url"]}"'
        in content
    )

    for field in (
        "new_department",
        "reason",
        "expected_department_id",
        "expected_updated_at",
        "expected_transfer_revision",
    ):
        assert (
            f'name="transfer-{field}"'
            in content
        )

def test_admin_sees_transfer_form(
    client,
    http_data,
):
    client.force_login(http_data["admin"])

    response = client.get(
        http_data["detail_url"],
    )

    assert response.status_code == 200
    assert response.context["can_transfer"] is True

@pytest.mark.parametrize(
    "role",
    [
        "author",
        "executor",
        "observer",
    ],
)
def test_non_manager_does_not_see_transfer_form(
    client,
    http_data,
    role,
):
    client.force_login(http_data[role])

    response = client.get(
        http_data["detail_url"],
    )

    assert response.status_code == 200
    assert response.context["can_transfer"] is False
    assert response.context["transfer_form"] is None

    assert (
        "Переадресовать заявку"
        not in response.content.decode("utf-8")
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
def test_closed_ticket_does_not_show_transfer_form(
    client,
    http_data,
    status,
    role,
):
    ticket = http_data["ticket"]

    ticket.status = status

    ticket.save(
        update_fields=[
            "status",
            "updated_at",
        ],
    )

    client.force_login(http_data[role])

    response = client.get(
        http_data["detail_url"],
    )

    assert response.status_code == 200
    assert response.context["can_transfer"] is False

def test_no_destinations_hides_transfer_button(
    client,
    http_data,
):
    data = http_data

    department = data["new_department"]

    department.is_active = False
    department.save(update_fields=["is_active"])

    client.force_login(data["manager"])

    response = client.get(
        data["detail_url"],
    )

    assert response.status_code == 200

    assert (
        response.context["has_transfer_departments"]
        is False
    )

    content = response.content.decode("utf-8")

    assert (
        "Нет других активных отделов"
        in content
    )

    assert "Переадресовать заявку" not in content

def test_transfer_requires_post(
    client,
    http_data,
):
    client.force_login(http_data["manager"])

    response = client.get(
        http_data["transfer_url"],
    )

    assert response.status_code == 405

def test_transfer_requires_authentication(
    client,
    http_data,
):
    response = client.post(
        http_data["transfer_url"],
        make_post_data(http_data),
    )

    assert response.status_code == 302
    assert "/login/" in response.url

def test_transfer_requires_csrf(
    http_data,
):
    client = Client(
        enforce_csrf_checks=True,
    )

    client.force_login(http_data["manager"])

    response = client.post(
        http_data["transfer_url"],
        make_post_data(http_data),
    )

    assert response.status_code == 403

    assert not (
        http_data["ticket"]
        .department_transfer_history.exists()
    )

def test_transfer_with_valid_csrf(
    http_data,
    settings,
):
    client = Client(
        enforce_csrf_checks=True,
    )

    client.force_login(http_data["manager"])

    response = client.get(
        http_data["detail_url"],
    )

    assert response.status_code == 200

    csrf_token = client.cookies[
        settings.CSRF_COOKIE_NAME
    ].value

    post_data = make_post_data(http_data)

    post_data["csrfmiddlewaretoken"] = csrf_token

    response = client.post(
        http_data["transfer_url"],
        post_data,
    )

    assert response.status_code == 302

    assert (
        http_data["ticket"]
        .department_transfer_history.count()
        == 1
    )

@pytest.mark.parametrize(
    "role,expected_status",
    [
        ("author", 403),
        ("executor", 403),
        ("observer", 403),
        ("new_manager", 404),
        ("outsider", 404),
    ],
)
def test_unauthorized_transfer_is_denied(
    client,
    http_data,
    role,
    expected_status,
):
    data = http_data

    client.force_login(data[role])

    response = client.post(
        data["transfer_url"],
        make_post_data(data),
    )

    assert response.status_code == expected_status

    data["ticket"].refresh_from_db()

    assert (
        data["ticket"].department
        == data["old_department"]
    )

    assert not (
        data["ticket"]
        .department_transfer_history.exists()
    )

@pytest.mark.parametrize(
    "status",
    [
        Ticket.Status.COMPLETED,
        Ticket.Status.REJECTED,
    ],
)
def test_closed_ticket_transfer_post_is_denied(
    client,
    http_data,
    status,
):
    data = http_data

    ticket = data["ticket"]

    ticket.status = status

    ticket.save(
        update_fields=[
            "status",
            "updated_at",
        ],
    )

    client.force_login(data["admin"])

    response = client.post(
        data["transfer_url"],
        make_post_data(data),
    )

    assert response.status_code == 403

    assert not (
        ticket.department_transfer_history.exists()
    )

def test_manager_transfer_redirects_to_ticket_list(
    client,
    http_data,
):
    data = http_data

    assign_ticket(
        ticket_id=data["ticket"].pk,
        assignee=data["executor"],
        actor=data["manager"],
    )

    data["ticket"].refresh_from_db()

    old_due_date = data["ticket"].due_date

    client.force_login(data["manager"])

    response = client.post(
        data["transfer_url"],
        make_post_data(data),
        follow=True,
    )

    assert response.status_code == 200

    assert response.redirect_chain == [
        (data["list_url"], 302),
    ]

    assert (
        "передана в отдел «1С»"
        in response.content.decode("utf-8")
    )

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department == data["new_department"]
    assert ticket.status == Ticket.Status.CREATED
    assert ticket.assignee is None
    assert ticket.assigned_at is None
    assert ticket.due_date == old_due_date

    assert (
        ticket.department_transfer_history.count()
        == 1
    )

    # Предыдущий руководитель потерял доступ.
    response = client.get(data["detail_url"])

    assert response.status_code == 404

    # Предыдущий исполнитель тоже потерял доступ.
    client.force_login(data["executor"])

    response = client.get(data["detail_url"])

    assert response.status_code == 404

    # Руководитель нового отдела получил доступ.
    client.force_login(data["new_manager"])

    response = client.get(data["detail_url"])

    assert response.status_code == 200
    assert response.context["can_transfer"] is True

    # Автор сохранил доступ к заявке.
    client.force_login(data["author"])

    response = client.get(data["detail_url"])

    assert response.status_code == 200
    assert response.context["can_transfer"] is False

def test_admin_transfer_redirects_to_ticket_detail(
    client,
    http_data,
):
    data = http_data

    client.force_login(data["admin"])

    response = client.post(
        data["transfer_url"],
        make_post_data(data),
        follow=True,
    )

    assert response.status_code == 200

    assert response.redirect_chain == [
        (data["detail_url"], 302),
    ]

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department == data["new_department"]

    history = (
        ticket.department_transfer_history.get()
    )

    assert (
        history.transferred_by
        == data["admin"]
    )

    assert (
        response.context["transfer_form"]
        .initial["expected_transfer_revision"]
        == history.pk
    )

@pytest.mark.parametrize(
    "independent_access",
    [
        "both_departments",
        "author",
    ],
)
def test_manager_retains_independent_access(
    client,
    http_data,
    independent_access,
):
    data = http_data

    manager = data["manager"]

    if independent_access == "both_departments":
        DepartmentMembership.objects.create(
            user=manager,
            department=data["new_department"],
            role=DepartmentMembership.Role.MANAGER,
        )

    else:
        ticket = data["ticket"]

        ticket.author = manager

        ticket.save(
            update_fields=[
                "author",
                "updated_at",
            ],
        )

    client.force_login(manager)

    response = client.post(
        data["transfer_url"],
        make_post_data(data),
    )

    assert response.status_code == 302
    assert response.url == data["detail_url"]

    response = client.get(data["detail_url"])

    assert response.status_code == 200

    assert response.context["can_transfer"] == (
        independent_access == "both_departments"
    )

@pytest.mark.parametrize(
    "invalid_case",
    [
        "current_department",
        "inactive_department",
        "missing_department",
        "empty_reason",
        "missing_snapshot",
    ],
)
def test_invalid_transfer_form_does_not_change_ticket(
    client,
    http_data,
    invalid_case,
):
    data = http_data

    post_data = make_post_data(data)

    if invalid_case == "current_department":
        post_data["transfer-new_department"] = (
            data["old_department"].pk
        )

    elif invalid_case == "inactive_department":
        post_data["transfer-new_department"] = (
            data["inactive_department"].pk
        )

    elif invalid_case == "missing_department":
        post_data.pop("transfer-new_department")

    elif invalid_case == "empty_reason":
        post_data["transfer-reason"] = "   "

    else:
        post_data.pop(
            "transfer-expected_transfer_revision"
        )

    client.force_login(data["manager"])

    response = client.post(
        data["transfer_url"],
        post_data,
    )

    assert response.status_code == 302
    assert response.url == data["detail_url"]

    data["ticket"].refresh_from_db()

    assert (
        data["ticket"].department
        == data["old_department"]
    )

    assert not (
        data["ticket"]
        .department_transfer_history.exists()
    )

def test_stale_transfer_form_rejected(
    client,
    http_data,
):
    data = http_data

    post_data = make_post_data(data)

    ticket = data["ticket"]

    Ticket.objects.filter(
        pk=ticket.pk,
    ).update(
        updated_at=(
            ticket.updated_at
            + timedelta(seconds=1)
        ),
    )

    client.force_login(data["manager"])

    response = client.post(
        data["transfer_url"],
        post_data,
        follow=True,
    )

    assert response.status_code == 200

    assert (
        "Заявка была изменена"
        in response.content.decode("utf-8")
    )

    ticket.refresh_from_db()

    assert ticket.department == data["old_department"]

    assert not (
        ticket.department_transfer_history.exists()
    )

@pytest.mark.parametrize(
    "exception_class,status_code",
    [
        (PermissionDenied, 403),
        (Ticket.DoesNotExist, 404),
    ],
)
def test_transfer_handles_access_lost_during_request(
    client,
    http_data,
    monkeypatch,
    exception_class,
    status_code,
):
    data = http_data

    def fail_transfer(*args, **kwargs):
        raise exception_class(
            "Заявка больше недоступна."
        )

    monkeypatch.setattr(
        "apps.tickets.views.transfer_ticket",
        fail_transfer,
    )

    client.force_login(data["manager"])

    response = client.post(
        data["transfer_url"],
        make_post_data(data),
    )

    assert response.status_code == status_code

    assert not (
        data["ticket"]
        .department_transfer_history.exists()
    )

@pytest.mark.parametrize(
    "action,service_name",
    [
        (
            "add_comment",
            "add_ticket_comment",
        ),
        (
            "upload_attachment",
            "add_ticket_attachments",
        ),
        (
            "delete_attachment",
            "delete_ticket_attachment",
        ),
    ],
)
def test_existing_actions_handle_lost_ticket_access(
    client,
    http_data,
    monkeypatch,
    action,
    service_name,
):
    data = http_data

    def fail_service(*args, **kwargs):
        raise Ticket.DoesNotExist(
            "Заявка недоступна."
        )

    monkeypatch.setattr(
        f"apps.tickets.views.{service_name}",
        fail_service,
    )

    url_args = [data["ticket"].number]

    if action == "add_comment":
        post_data = {
            "text": "Тестовый комментарий.",
        }

    elif action == "upload_attachment":
        post_data = {
            "file": SimpleUploadedFile(
                "test.txt",
                b"Test file",
            ),
        }

    else:
        url_args.append(1)
        post_data = {}

    url = reverse(
        f"tickets:{action}",
        args=url_args,
    )

    client.force_login(data["manager"])

    response = client.post(
        url,
        post_data,
    )

    assert response.status_code == 404
