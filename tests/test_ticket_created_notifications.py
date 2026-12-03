
from datetime import timedelta

import pytest

from django.contrib import admin
from django.db import transaction
from django.test import RequestFactory
from django.urls import reverse
from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.services import (
    enqueue_ticket_created_notification,
)
from apps.organization.models import Department
from apps.tickets.models import Ticket


pytestmark = pytest.mark.django_db


@pytest.fixture
def author(django_user_model):
    return django_user_model.objects.create_user(
        username="notify_created_author",
        email="notify_author@example.com",
        password="TestPassword123!",
        first_name="Иван",
        last_name="Иванов",
    )


@pytest.fixture
def department():
    return Department.objects.create(
        name="Отдел уведомлений",
        code="notify_created",
        notification_email="it@example.com",
    )


@pytest.fixture
def ticket_data(author, department):
    return {
        "author": author,
        "department": department,
        "title": "Проверка уведомлений",
        "description": "Тест создания заявки",
        "requested_due_date": (
            timezone.localdate() + timedelta(days=7)
        ),
    }


def test_notification_created_automatically(ticket_data):
    ticket = Ticket.objects.create(**ticket_data)

    notification = EmailNotification.objects.get(
        ticket=ticket,
    )

    assert (
        notification.event
        == EmailNotification.Event.TICKET_CREATED
    )
    assert notification.status == EmailNotification.Status.PENDING
    assert notification.recipient == "it@example.com"
    assert notification.attempts == 0
    assert notification.next_attempt_at is not None


def test_notification_contains_ticket_details(ticket_data):
    ticket = Ticket.objects.create(**ticket_data)
    notification = EmailNotification.objects.get(ticket=ticket)

    assert str(ticket.number) in notification.subject
    assert ticket.title in notification.body
    assert ticket.department.name in notification.body
    assert "Иванов Иван" in notification.body
    assert f"/tickets/{ticket.number}/" in notification.body


def test_notification_uses_portal_base_url(ticket_data, settings):
    settings.PORTAL_BASE_URL = "https://portal.example.com"

    ticket = Ticket.objects.create(**ticket_data)
    notification = EmailNotification.objects.get(ticket=ticket)

    assert (
        f"https://portal.example.com/tickets/{ticket.number}/"
        in notification.body
    )


def test_no_duplicate_on_ticket_update(ticket_data):
    ticket = Ticket.objects.create(**ticket_data)

    ticket.title = "Изменённое название"
    ticket.save(update_fields=["title"])

    assert EmailNotification.objects.filter(ticket=ticket).count() == 1


def test_enqueue_is_idempotent(ticket_data):
    ticket = Ticket.objects.create(**ticket_data)

    first, first_created = enqueue_ticket_created_notification(
        ticket_id=ticket.pk,
    )
    second, second_created = enqueue_ticket_created_notification(
        ticket_id=ticket.pk,
    )

    assert first.pk == second.pk
    assert first_created is False
    assert second_created is False
    assert EmailNotification.objects.filter(ticket=ticket).count() == 1


def test_missing_department_email_is_skipped(ticket_data, department):
    department.notification_email = ""
    department.save(update_fields=["notification_email"])

    ticket = Ticket.objects.create(**ticket_data)
    notification = EmailNotification.objects.get(ticket=ticket)

    assert notification.status == EmailNotification.Status.SKIPPED
    assert notification.recipient == ""
    assert notification.next_attempt_at is None
    assert notification.attempts == 0
    assert notification.last_error


def test_invalid_department_email_is_skipped(ticket_data, department):
    department.notification_email = "invalid-email"
    department.save(update_fields=["notification_email"])

    ticket = Ticket.objects.create(**ticket_data)
    notification = EmailNotification.objects.get(ticket=ticket)

    assert notification.status == EmailNotification.Status.SKIPPED
    assert notification.recipient == ""
    assert notification.last_error


def test_email_is_normalized(ticket_data, department):
    department.notification_email = "  it@example.com  "
    department.save(update_fields=["notification_email"])

    ticket = Ticket.objects.create(**ticket_data)
    notification = EmailNotification.objects.get(ticket=ticket)

    assert notification.recipient == "it@example.com"


def test_notification_is_snapshot(ticket_data, department):
    ticket = Ticket.objects.create(**ticket_data)
    notification = EmailNotification.objects.get(ticket=ticket)

    original_body = notification.body
    original_recipient = notification.recipient

    ticket.title = "Новое название"
    ticket.save(update_fields=["title"])

    department.notification_email = "new@example.com"
    department.save(update_fields=["notification_email"])

    notification.refresh_from_db()

    assert notification.body == original_body
    assert notification.recipient == original_recipient


def test_notification_and_ticket_rollback_together(ticket_data):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            Ticket.objects.create(**ticket_data)
            raise RuntimeError("Rollback test")

    assert Ticket.objects.count() == 0
    assert EmailNotification.objects.count() == 0


def test_multiple_tickets_have_distinct_notifications(ticket_data):
    first = Ticket.objects.create(**ticket_data)
    second = Ticket.objects.create(**ticket_data)

    first_notification = EmailNotification.objects.get(ticket=first)
    second_notification = EmailNotification.objects.get(ticket=second)

    assert first_notification.deduplication_key != (
        second_notification.deduplication_key
    )
    assert EmailNotification.objects.count() == 2


def test_no_real_email_is_sent(ticket_data, mailoutbox):
    Ticket.objects.create(**ticket_data)

    assert len(mailoutbox) == 0
    assert EmailNotification.objects.count() == 1


def test_ticket_admin_save_creates_notification(
    ticket_data,
    django_user_model,
):
    superuser = django_user_model.objects.create_superuser(
        username="notify_created_admin",
        email="notify_admin@example.com",
        password="AdminPassword123!",
    )

    request = RequestFactory().post("/admin/tickets/ticket/add/")
    request.user = superuser

    model_admin = admin.site._registry[Ticket]

    ticket = Ticket(**ticket_data)

    model_admin.save_model(
        request,
        ticket,
        form=None,
        change=False,
    )

    assert ticket.pk is not None
    assert EmailNotification.objects.filter(
        ticket=ticket,
        event=EmailNotification.Event.TICKET_CREATED,
    ).count() == 1


def test_portal_creation_creates_notification(
    client,
    ticket_data,
    author,
    department,
):
    client.force_login(author)

    response = client.post(
        reverse("tickets:create"),
        {
            "department": department.pk,
            "title": ticket_data["title"],
            "description": ticket_data["description"],
            "requested_due_date": (
                ticket_data["requested_due_date"].isoformat()
            ),
        },
    )

    assert response.status_code == 302

    ticket = Ticket.objects.get(
        title=ticket_data["title"],
    )

    assert EmailNotification.objects.filter(
        ticket=ticket,
        event=EmailNotification.Event.TICKET_CREATED,
    ).count() == 1


def test_creation_notification_key_is_stable(ticket_data):
    ticket = Ticket.objects.create(**ticket_data)
    notification = EmailNotification.objects.get(ticket=ticket)

    assert notification.deduplication_key == (
        f"ticket:{ticket.pk}:created"
    )


def test_missing_email_does_not_block_ticket_creation(
    ticket_data,
    department,
):
    department.notification_email = ""
    department.save(update_fields=["notification_email"])

    ticket = Ticket.objects.create(**ticket_data)

    assert ticket.pk is not None
    assert EmailNotification.objects.filter(
        ticket=ticket,
        status=EmailNotification.Status.SKIPPED,
    ).exists()
