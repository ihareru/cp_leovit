import os

from datetime import timedelta
from email.utils import parseaddr
from io import StringIO
from urllib.parse import urlsplit

import pytest

from django.contrib.auth import get_user_model
from django.core.management import call_command
from django.core.validators import validate_email
from django.utils import timezone

from apps.notifications.models import EmailNotification

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.models import Ticket, TicketCounter

from apps.tickets.services import (
    get_ticket_transfer_revision,
    transfer_ticket,
)


pytestmark = [
    pytest.mark.django_db(transaction=True),

    pytest.mark.skipif(
        os.environ.get("LEOVIT_RUN_LIVE_EXCHANGE") != "1",
        reason="Live Exchange test is disabled",
    ),
]


def test_real_exchange_transfer_delivery(settings):
    recipient = os.environ.get(
        "LEOVIT_EXCHANGE_TEST_RECIPIENT",
        "",
    ).strip()

    if not recipient:
        pytest.fail(
            "Test recipient email is not configured."
        )

    validate_email(recipient)

    if not settings.ACTIVESYNC_USERNAME:
        pytest.fail(
            "ACTIVESYNC_USERNAME is not configured."
        )

    if not settings.ACTIVESYNC_PASSWORD:
        pytest.fail(
            "ACTIVESYNC_PASSWORD is not configured."
        )

    assert (
        urlsplit(settings.ACTIVESYNC_URL).hostname
        == "mail.leovit.ru"
    )

    assert (
        settings.ACTIVESYNC_SENDER_EMAIL.casefold()
        == "cpservice@leovit.ru"
    )

    assert (
        parseaddr(settings.DEFAULT_FROM_EMAIL)[1].casefold()
        == settings.ACTIVESYNC_SENDER_EMAIL.casefold()
    )

    settings.EMAIL_BACKEND = (
        "apps.notifications.backends.activesync."
        "ActiveSyncEmailBackend"
    )

    # Используем только чистую тестовую очередь.
    assert EmailNotification.objects.count() == 0

    TicketCounter.objects.get_or_create(
        name="tickets",
    )

    User = get_user_model()

    author = User.objects.create_user(
        username="live_exchange_author",
        email=recipient,
    )

    manager = User.objects.create_user(
        username="live_exchange_manager",
        email="live_exchange_manager@example.com",
    )

    source = Department.objects.create(
        name="Тестовый отдел ИТ",
        code="live-exchange-it",
        notification_email="",
    )

    target = Department.objects.create(
        name="Тестовый отдел 1С",
        code="live-exchange-1c",
        notification_email=recipient,
    )

    DepartmentMembership.objects.create(
        user=manager,
        department=source,
        role=DepartmentMembership.Role.MANAGER,
    )

    ticket = Ticket.objects.create(
        author=author,
        department=source,
        title="[ТЕСТ EXCHANGE] Переадресация заявки",
        description="Контрольная проверка уведомлений.",
        requested_due_date=(
            timezone.localdate() + timedelta(days=7)
        ),
    )

    ticket.refresh_from_db()

    ticket = transfer_ticket(
        ticket_id=ticket.pk,
        new_department_id=target.pk,
        actor=manager,
        reason=(
            "Тестирование отправки двух уведомлений "
            "через корпоративный Exchange."
        ),
        expected_department_id=ticket.department_id,
        expected_updated_at=ticket.updated_at,
        expected_transfer_revision=(
            get_ticket_transfer_revision(ticket.pk)
        ),
    )

    pending = EmailNotification.objects.filter(
        status=EmailNotification.Status.PENDING,
    )

    assert pending.count() == 2

    assert set(
        pending.values_list("recipient", flat=True)
    ) == {recipient}

    stdout = StringIO()
    stderr = StringIO()

    call_command(
        "process_notification_queue",
        limit=2,
        recovery_limit=100,
        stdout=stdout,
        stderr=stderr,
    )

    print(stdout.getvalue())

    notifications = EmailNotification.objects.filter(
        ticket=ticket,
        event__in=[
            EmailNotification.Event.TICKET_TRANSFERRED_AUTHOR,
            EmailNotification.Event.TICKET_TRANSFERRED_DEPARTMENT,
        ],
    )

    assert notifications.count() == 2

    for notification in notifications:
        notification.refresh_from_db()

        assert notification.status == (
            EmailNotification.Status.SENT
        ), {
            "event": notification.event,
            "status": notification.status,
            "last_error": notification.last_error,
        }

        assert notification.attempts == 1
        assert notification.sent_at is not None

    assert EmailNotification.objects.filter(
        ticket=ticket,
        status=EmailNotification.Status.SKIPPED,
        event=EmailNotification.Event.TICKET_CREATED,
    ).count() == 1
