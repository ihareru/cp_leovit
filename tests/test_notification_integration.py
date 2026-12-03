
from datetime import timedelta
from io import StringIO
from unittest.mock import patch

import pytest

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone


from apps.notifications.models import EmailNotification
from apps.notifications.queue import claim_next_notification

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.models import Ticket, TicketCounter

from apps.tickets.services import (
    assign_ticket,
    change_ticket_due_date,
    complete_ticket,
    reject_ticket,
    take_ticket,
)


pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture(autouse=True)
def ensure_ticket_counter(transactional_db):
    """
    Восстанавливает счётчик номеров заявок перед каждым
    интеграционным тестом.

    При использовании transaction=True Django очищает
    таблицы базы данных после каждого теста, включая
    записи, созданные миграциями данных.
    """
    TicketCounter.objects.get_or_create(
        name="tickets",
    )


@pytest.fixture(autouse=True)
def notification_settings(settings):
    settings.EMAIL_BACKEND = (
        "django.core.mail.backends.locmem.EmailBackend"
    )

    settings.EMAIL_NOTIFICATION_MAX_ATTEMPTS = 5

    settings.EMAIL_NOTIFICATION_RETRY_DELAYS = [
        60,
        300,
        900,
        3600,
    ]

    settings.EMAIL_NOTIFICATION_PROCESSING_TIMEOUT = 300

    settings.PORTAL_BASE_URL = (
        "https://portal.example.com"
    )


@pytest.fixture
def author():
    return get_user_model().objects.create_user(
        username="integration_author",
        email="author@example.com",
        password="TestPassword123!",
        first_name="Иван",
        last_name="Иванов",
    )


@pytest.fixture
def department():
    return Department.objects.create(
        name="Интеграционный отдел",
        code="integration_department",
        notification_email="department@example.com",
    )


@pytest.fixture
def executor(department):
    user = get_user_model().objects.create_user(
        username="integration_executor",
        email="executor@example.com",
        password="TestPassword123!",
        first_name="Пётр",
        last_name="Петров",
    )

    DepartmentMembership.objects.create(
        user=user,
        department=department,
        role=DepartmentMembership.Role.EXECUTOR,
    )

    return user


@pytest.fixture
def manager(department):
    user = get_user_model().objects.create_user(
        username="integration_manager",
        email="manager@example.com",
        password="TestPassword123!",
        first_name="Сергей",
        last_name="Сергеев",
    )

    DepartmentMembership.objects.create(
        user=user,
        department=department,
        role=DepartmentMembership.Role.MANAGER,
    )

    return user


@pytest.fixture
def ticket_factory(author, department):
    def create_ticket(**kwargs):
        data = {
            "author": author,
            "department": department,
            "title": "Интеграционная проверка заявки",
            "description": "Проверка системы уведомлений",
            "requested_due_date": (
                timezone.localdate()
                + timedelta(days=7)
            ),
        }

        data.update(kwargs)

        return Ticket.objects.create(**data)

    return create_ticket


@pytest.fixture
def ticket(ticket_factory):
    return ticket_factory()


def run_queue(
    *,
    limit=100,
    recovery_limit=100,
    dry_run=False,
):
    stdout = StringIO()
    stderr = StringIO()

    call_command(
        "process_notification_queue",
        limit=limit,
        recovery_limit=recovery_limit,
        dry_run=dry_run,
        stdout=stdout,
        stderr=stderr,
    )

    return stdout.getvalue()


def get_notification(ticket, event):
    return EmailNotification.objects.get(
        ticket=ticket,
        event=event,
    )


def make_notification_ready(notification):
    EmailNotification.objects.filter(
        pk=notification.pk,
    ).update(
        next_attempt_at=(
            timezone.now()
            - timedelta(seconds=1)
        ),
    )

    notification.refresh_from_db()


def get_outbox():
    return getattr(mail, "outbox", [])


def test_creation_and_delivery(ticket):
    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    assert notification.status == (
        EmailNotification.Status.PENDING
    )

    assert len(get_outbox()) == 0

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert notification.attempts == 1
    assert notification.sent_at is not None
    assert notification.processing_token is None
    assert notification.processing_started_at is None
    assert notification.next_attempt_at is None

    assert len(get_outbox()) == 1

    message = get_outbox()[0]

    assert message.to == [
        "department@example.com",
    ]

    assert message.subject == notification.subject
    assert message.body == notification.body

    assert f"№{ticket.number}" in message.subject
    assert ticket.title in message.body


def test_taking_ticket_does_not_send_new_notification(
    ticket,
    executor,
):
    run_queue()

    take_ticket(
        ticket_id=ticket.pk,
        actor=executor,
    )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.IN_PROGRESS

    run_queue()

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 1

    assert len(get_outbox()) == 1


def test_assignment_does_not_send_new_notification(
    ticket,
    executor,
    manager,
):
    run_queue()

    assign_ticket(
        ticket_id=ticket.pk,
        assignee=executor,
        actor=manager,
    )

    ticket.refresh_from_db()

    assert ticket.assignee_id == executor.pk

    run_queue()

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 1

    assert len(get_outbox()) == 1


def test_due_date_change_does_not_send_notification(
    ticket,
    executor,
):
    run_queue()

    take_ticket(
        ticket_id=ticket.pk,
        actor=executor,
    )

    ticket.refresh_from_db()

    new_due_date = (
        timezone.localdate()
        + timedelta(days=14)
    )

    change_ticket_due_date(
        ticket=ticket,
        new_due_date=new_due_date,
        changed_by=executor,
        reason="Изменение срока выполнения",
    )

    ticket.refresh_from_db()

    assert ticket.due_date == new_due_date

    run_queue()

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 1

    assert len(get_outbox()) == 1


def test_complete_ticket_full_lifecycle(
    ticket,
    executor,
):
    run_queue()

    take_ticket(
        ticket_id=ticket.pk,
        actor=executor,
    )

    complete_ticket(
        ticket_id=ticket.pk,
        actor=executor,
        comment="Работы выполнены успешно.",
    )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.COMPLETED

    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_COMPLETED,
    )

    assert notification.status == (
        EmailNotification.Status.PENDING
    )

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert len(get_outbox()) == 2

    message = get_outbox()[1]

    assert message.to == ["author@example.com"]

    assert "Работы выполнены успешно." in message.body

    assert EmailNotification.objects.filter(
        ticket=ticket,
        status=EmailNotification.Status.SENT,
    ).count() == 2


def test_reject_ticket_full_lifecycle(
    ticket,
    manager,
):
    run_queue()

    reject_ticket(
        ticket_id=ticket.pk,
        actor=manager,
        reason="Недостаточно исходных данных.",
    )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.REJECTED

    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_REJECTED,
    )

    assert notification.status == (
        EmailNotification.Status.PENDING
    )

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert len(get_outbox()) == 2

    message = get_outbox()[1]

    assert message.to == ["author@example.com"]

    assert (
        "Недостаточно исходных данных."
        in message.body
    )


def test_missing_department_email(
    department,
    ticket_factory,
):
    department.notification_email = ""

    department.save(
        update_fields=["notification_email"],
    )

    ticket = ticket_factory()

    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SKIPPED
    )

    assert notification.attempts == 0
    assert notification.last_error
    assert len(get_outbox()) == 0


def test_missing_author_email(
    ticket,
    author,
    executor,
):
    run_queue()

    author.email = ""

    author.save(
        update_fields=["email"],
    )

    take_ticket(
        ticket_id=ticket.pk,
        actor=executor,
    )

    complete_ticket(
        ticket_id=ticket.pk,
        actor=executor,
        comment="Заявка исполнена.",
    )

    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_COMPLETED,
    )

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SKIPPED
    )

    assert notification.attempts == 0
    assert notification.last_error
    assert len(get_outbox()) == 1


def test_delivery_failure_schedules_retry(ticket):
    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    with patch(
        "django.core.mail.EmailMessage.send",
        side_effect=OSError(
            "Simulated mail server failure"
        ),
    ):
        run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.RETRY
    )

    assert notification.attempts == 1
    assert notification.sent_at is None
    assert notification.next_attempt_at is not None
    assert notification.processing_token is None
    assert notification.last_error

    assert len(get_outbox()) == 0


def test_retry_succeeds_after_mail_server_recovery(
    ticket,
):
    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    with patch(
        "django.core.mail.EmailMessage.send",
        side_effect=OSError(
            "Simulated mail server failure"
        ),
    ):
        run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.RETRY
    )

    # Повторная попытка ещё не наступила.
    run_queue()

    notification.refresh_from_db()

    assert notification.attempts == 1
    assert len(get_outbox()) == 0

    # Переносим время следующей попытки,
    # не ожидая реального истечения интервала.
    make_notification_ready(notification)

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert notification.attempts == 2
    assert notification.sent_at is not None
    assert notification.last_error == ""

    assert len(get_outbox()) == 1


def test_notification_fails_after_all_attempts(ticket):
    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    with patch(
        "django.core.mail.EmailMessage.send",
        side_effect=OSError(
            "Simulated mail server failure"
        ),
    ) as send_mock:

        for attempt in range(
            1,
            notification.max_attempts + 1,
        ):
            run_queue()

            notification.refresh_from_db()

            assert notification.attempts == attempt

            if attempt < notification.max_attempts:
                assert notification.status == (
                    EmailNotification.Status.RETRY
                )

                make_notification_ready(notification)

        assert send_mock.call_count == (
            notification.max_attempts
        )

    assert notification.status == (
        EmailNotification.Status.FAILED
    )

    assert notification.next_attempt_at is None
    assert notification.sent_at is None
    assert notification.processing_token is None

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.FAILED
    )

    assert len(get_outbox()) == 0


def test_recovery_after_worker_crash(ticket):
    notification = claim_next_notification()

    assert notification is not None
    assert notification.ticket_id == ticket.pk

    assert notification.status == (
        EmailNotification.Status.PROCESSING
    )

    assert notification.attempts == 1

    EmailNotification.objects.filter(
        pk=notification.pk,
    ).update(
        processing_started_at=(
            timezone.now()
            - timedelta(seconds=301)
        ),
    )

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.RETRY
    )

    assert notification.processing_token is None
    assert notification.processing_started_at is None

    make_notification_ready(notification)

    run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert notification.attempts == 2
    assert len(get_outbox()) == 1


def test_sent_notification_is_not_sent_again(ticket):
    run_queue()
    run_queue()
    run_queue()

    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert notification.attempts == 1

    assert len(get_outbox()) == 1


def test_ticket_and_notification_rollback(
    ticket_factory,
):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            ticket = ticket_factory()

            assert EmailNotification.objects.filter(
                ticket=ticket,
            ).exists()

            raise RuntimeError(
                "Simulated transaction rollback"
            )

    assert Ticket.objects.count() == 0
    assert EmailNotification.objects.count() == 0

    run_queue()

    assert len(get_outbox()) == 0


def test_dry_run_does_not_change_queue(ticket):
    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    before = EmailNotification.objects.filter(
        pk=notification.pk,
    ).values().get()

    run_queue(dry_run=True)

    after = EmailNotification.objects.filter(
        pk=notification.pk,
    ).values().get()

    assert before == after
    assert len(get_outbox()) == 0


def test_processing_limit(ticket_factory):
    for number in range(3):
        ticket_factory(
            title=f"Заявка для проверки лимита {number}",
        )

    run_queue(limit=2)

    assert EmailNotification.objects.filter(
        status=EmailNotification.Status.SENT,
    ).count() == 2

    assert EmailNotification.objects.filter(
        status=EmailNotification.Status.PENDING,
    ).count() == 1

    assert len(get_outbox()) == 2

    run_queue(limit=2)

    assert EmailNotification.objects.filter(
        status=EmailNotification.Status.SENT,
    ).count() == 3

    assert len(get_outbox()) == 3


def test_notification_failure_does_not_block_other_mail(
    ticket_factory,
):
    first_ticket = ticket_factory(
        title="Первая заявка",
    )

    second_ticket = ticket_factory(
        title="Вторая заявка",
    )

    first_notification = get_notification(
        first_ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    second_notification = get_notification(
        second_ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    original_send = mail.EmailMessage.send

    def selective_send(message, *args, **kwargs):
        if message.subject == first_notification.subject:
            raise OSError(
                "Simulated mail server failure"
            )

        return original_send(
            message,
            *args,
            **kwargs,
        )

    with patch(
        "django.core.mail.EmailMessage.send",
        new=selective_send,
    ):
        run_queue()

    first_notification.refresh_from_db()
    second_notification.refresh_from_db()

    assert first_notification.status == (
        EmailNotification.Status.RETRY
    )

    assert second_notification.status == (
        EmailNotification.Status.SENT
    )

    assert len(get_outbox()) == 1

    assert get_outbox()[0].subject == (
        second_notification.subject
    )


def test_message_id_is_preserved_between_attempts(
    ticket,
):
    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    message_ids = []

    original_send = mail.EmailMessage.send

    def capture_send(message, *args, **kwargs):
        message_ids.append(
            message.extra_headers["Message-ID"]
        )

        if len(message_ids) == 1:
            raise OSError(
                "Simulated mail server failure"
            )

        return original_send(
            message,
            *args,
            **kwargs,
        )

    with patch(
        "django.core.mail.EmailMessage.send",
        new=capture_send,
    ):
        run_queue()

        notification.refresh_from_db()

        assert notification.status == (
            EmailNotification.Status.RETRY
        )

        make_notification_ready(notification)

        run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.SENT
    )

    assert len(message_ids) == 2
    assert message_ids[0] == message_ids[1]
    assert len(get_outbox()) == 1


def test_completion_rollback_preserves_ticket_state(
    ticket,
    executor,
):
    take_ticket(
        ticket_id=ticket.pk,
        actor=executor,
    )

    with pytest.raises(RuntimeError):
        with transaction.atomic():
            complete_ticket(
                ticket_id=ticket.pk,
                actor=executor,
                comment="Проверка отката.",
            )

            assert EmailNotification.objects.filter(
                ticket=ticket,
                event=EmailNotification.Event.TICKET_COMPLETED,
            ).exists()

            raise RuntimeError(
                "Simulated transaction rollback"
            )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.IN_PROGRESS

    assert not EmailNotification.objects.filter(
        ticket=ticket,
        event=EmailNotification.Event.TICKET_COMPLETED,
    ).exists()

    run_queue()

    assert len(get_outbox()) == 1

    assert get_outbox()[0].to == [
        "department@example.com",
    ]


def test_rejection_rollback_preserves_ticket_state(
    ticket,
    manager,
):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            reject_ticket(
                ticket_id=ticket.pk,
                actor=manager,
                reason="Проверка отката.",
            )

            assert EmailNotification.objects.filter(
                ticket=ticket,
                event=EmailNotification.Event.TICKET_REJECTED,
            ).exists()

            raise RuntimeError(
                "Simulated transaction rollback"
            )

    ticket.refresh_from_db()

    assert ticket.status == Ticket.Status.CREATED

    assert not EmailNotification.objects.filter(
        ticket=ticket,
        event=EmailNotification.Event.TICKET_REJECTED,
    ).exists()

    run_queue()

    assert len(get_outbox()) == 1


def test_database_error_during_delivery_is_not_mail_error(
    ticket,
):
    notification = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    with patch(
        "apps.notifications.worker.send_notification",
        side_effect=DatabaseError(
            "Simulated database failure"
        ),
    ):
        with pytest.raises(
            CommandError,
            match="Ошибка базы данных",
        ):
            run_queue()

    notification.refresh_from_db()

    assert notification.status == (
        EmailNotification.Status.PROCESSING
    )

    assert notification.attempts == 1
    assert notification.processing_token is not None
    assert notification.processing_started_at is not None
    assert notification.next_attempt_at is None
    assert notification.sent_at is None
    assert notification.last_error == ""

    assert len(get_outbox()) == 0
