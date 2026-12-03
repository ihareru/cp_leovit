
from datetime import timedelta

import pytest

from django.contrib import admin
from django.contrib.auth.models import Permission
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.notifications.admin import (
    EmailNotificationAdmin,
)
from apps.notifications.models import (
    EmailNotification,
)
from apps.organization.models import Department
from apps.tickets.models import Ticket


pytestmark = pytest.mark.django_db


@pytest.fixture
def superuser(django_user_model):
    return django_user_model.objects.create_superuser(
        username="notification_admin",
        email="admin@example.com",
        password="AdminPassword123!",
    )


@pytest.fixture
def staff_user(django_user_model):
    user = django_user_model.objects.create_user(
        username="notification_staff",
        email="staff@example.com",
        password="TestPassword123!",
        is_staff=True,
    )

    permissions = Permission.objects.filter(
        content_type__app_label="notifications",
        content_type__model="emailnotification",
    )

    user.user_permissions.add(
        *permissions,
    )

    return user


@pytest.fixture
def notification(superuser):
    department = Department.objects.create(
        name="ИТ",
        code="notification_admin_it",
        notification_email="it@example.com",
    )

    ticket = Ticket.objects.create(
        author=superuser,
        department=department,
        title="Тест очереди",
        description="Проверка Django Admin",
        requested_due_date=(
            timezone.localdate()
            + timedelta(days=7)
        ),
    )

    # Удаляем автоматически созданное уведомление,
    # чтобы тестировать подготовленную запись.
    EmailNotification.objects.filter(
        ticket=ticket,
    ).delete()

    return EmailNotification.objects.create(
        ticket=ticket,
        ticket_number=ticket.number,
        event=(
            EmailNotification.Event.TICKET_CREATED
        ),
        recipient="it@example.com",
        subject="Тестовое уведомление",
        body="Текст уведомления",
        deduplication_key=(
            f"ticket:{ticket.pk}:created"
        ),
    )


@pytest.fixture
def model_admin():
    return EmailNotificationAdmin(
        EmailNotification,
        admin.site,
    )


def test_model_registered_in_admin():
    assert admin.site.is_registered(
        EmailNotification,
    )


def test_superuser_can_view_notification_list(
    client,
    superuser,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "notifications_emailnotification_changelist"
        ),
    )

    assert response.status_code == 200


def test_superuser_can_view_notification_detail(
    client,
    superuser,
    notification,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "notifications_emailnotification_change",
            args=[notification.pk],
        ),
    )

    assert response.status_code == 200

    assert (
        "it@example.com"
        in response.content.decode("utf-8")
    )


def test_staff_cannot_view_notification_list(
    client,
    staff_user,
):
    client.force_login(staff_user)

    response = client.get(
        reverse(
            "admin:"
            "notifications_emailnotification_changelist"
        ),
    )

    assert response.status_code == 403


def test_staff_cannot_view_notification_detail(
    client,
    staff_user,
    notification,
):
    client.force_login(staff_user)

    response = client.get(
        reverse(
            "admin:"
            "notifications_emailnotification_change",
            args=[notification.pk],
        ),
    )

    assert response.status_code == 403


def test_superuser_cannot_add_notification(
    client,
    superuser,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "notifications_emailnotification_add"
        ),
    )

    assert response.status_code == 403


def test_superuser_cannot_delete_notification(
    client,
    superuser,
    notification,
):
    client.force_login(superuser)

    response = client.get(
        reverse(
            "admin:"
            "notifications_emailnotification_delete",
            args=[notification.pk],
        ),
    )

    assert response.status_code == 403


def test_superuser_cannot_change_notification(
    client,
    superuser,
    notification,
):
    client.force_login(superuser)

    response = client.post(
        reverse(
            "admin:"
            "notifications_emailnotification_change",
            args=[notification.pk],
        ),
        {
            "recipient": "other@example.com",
            "status": "sent",
        },
    )

    assert response.status_code == 403

    notification.refresh_from_db()

    assert (
        notification.recipient
        == "it@example.com"
    )

    assert (
        notification.status
        == EmailNotification.Status.PENDING
    )


def test_notification_admin_attempts_display(
    model_admin,
    notification,
):
    assert (
        model_admin.attempts_display(
            notification,
        )
        == "0/5"
    )


def test_notification_admin_has_no_actions(
    model_admin,
    superuser,
):
    request = RequestFactory().get(
        "/admin/",
    )

    request.user = superuser

    assert model_admin.get_actions(request) == {}


def test_notification_admin_all_fields_readonly(
    model_admin,
):
    field_names = {
        field.name
        for field
        in EmailNotification._meta.fields
    }

    assert field_names.issubset(
        set(model_admin.readonly_fields),
    )


def test_notification_admin_module_access(
    model_admin,
    superuser,
    staff_user,
):
    request = RequestFactory().get(
        "/admin/",
    )

    request.user = superuser

    assert model_admin.has_module_permission(
        request,
    )

    request.user = staff_user

    assert not model_admin.has_module_permission(
        request,
    )
