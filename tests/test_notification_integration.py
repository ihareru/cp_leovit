
from datetime import timedelta
from io import StringIO
from email import policy
from email.parser import BytesParser
from unittest.mock import MagicMock, patch

import pytest

from django.contrib.auth import get_user_model
from django.core import mail
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import DatabaseError, transaction
from django.utils import timezone


from apps.notifications.models import EmailNotification
from apps.notifications.queue import claim_next_notification
from apps.notifications.delivery import get_notification_message_id

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.models import Ticket, TicketCounter

from apps.tickets.services import (
    assign_ticket,
    change_ticket_due_date,
    complete_ticket,
    get_ticket_transfer_revision,
    reject_ticket,
    take_ticket,
    transfer_ticket,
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


TRANSFER_EVENTS = (
    EmailNotification.Event.TICKET_TRANSFERRED_AUTHOR,
    EmailNotification.Event.TICKET_TRANSFERRED_DEPARTMENT,
)


@pytest.fixture
def target_department():
    return Department.objects.create(
        name="Отдел 1С",
        code="integration_transfer_target",
        notification_email="1c@example.com",
    )


@pytest.fixture
def target_manager(target_department):
    user = get_user_model().objects.create_user(
        username="integration_target_manager",
        email="target_manager@example.com",
        password="TestPassword123!",
    )

    DepartmentMembership.objects.create(
        user=user,
        department=target_department,
        role=DepartmentMembership.Role.MANAGER,
    )

    return user


@pytest.fixture
def target_executor(target_department):
    user = get_user_model().objects.create_user(
        username="integration_target_executor",
        email="target_executor@example.com",
        password="TestPassword123!",
    )

    DepartmentMembership.objects.create(
        user=user,
        department=target_department,
        role=DepartmentMembership.Role.EXECUTOR,
    )

    return user


def transfer_for_integration(
    ticket,
    *,
    actor,
    destination,
    reason="Вопрос относится к сопровождению 1С.",
):
    ticket.refresh_from_db()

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


def get_transfer_notifications(ticket):
    return EmailNotification.objects.filter(
        ticket=ticket,
        event__in=TRANSFER_EVENTS,
    )


def assert_notification_delivered(
    notification,
    *,
    attempts=1,
):
    notification.refresh_from_db()

    assert (
        notification.status
        == EmailNotification.Status.SENT
    )

    assert notification.attempts == attempts
    assert notification.sent_at is not None
    assert notification.processing_token is None
    assert notification.processing_started_at is None
    assert notification.next_attempt_at is None
    assert notification.last_error == ""

    message_id = get_notification_message_id(
        notification,
    )

    messages = [
        message
        for message in get_outbox()
        if message.extra_headers.get("Message-ID")
        == message_id
    ]

    assert len(messages) == 1

    message = messages[0]

    assert message.to == [notification.recipient]
    assert message.subject == notification.subject
    assert message.body == notification.body


@pytest.mark.parametrize(
    "start_work",
    [False, True],
)
def test_transfer_and_delivery(
    ticket,
    manager,
    executor,
    target_department,
    start_work,
):
    run_queue()

    original_due_date = ticket.due_date

    if start_work:
        take_ticket(
            ticket_id=ticket.pk,
            actor=executor,
        )

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    ticket.refresh_from_db()

    assert ticket.department_id == target_department.pk
    assert ticket.status == Ticket.Status.CREATED
    assert ticket.assignee_id is None
    assert ticket.assigned_at is None
    assert ticket.due_date == original_due_date

    notifications = list(
        get_transfer_notifications(ticket)
    )

    assert len(notifications) == 2

    assert all(
        item.status == EmailNotification.Status.PENDING
        for item in notifications
    )

    assert len(get_outbox()) == 1

    run_queue()

    assert len(get_outbox()) == 3

    for notification in notifications:
        assert_notification_delivered(notification)

    assert {
        item.recipient
        for item in notifications
    } == {
        "author@example.com",
        "1c@example.com",
    }

    # Повторный запуск не отправляет письма заново.
    run_queue()
    run_queue()

    assert len(get_outbox()) == 3

    for notification in notifications:
        assert_notification_delivered(notification)


def test_transfer_with_pending_creation_notification(
    ticket,
    manager,
    target_department,
):
    original = get_notification(
        ticket,
        EmailNotification.Event.TICKET_CREATED,
    )

    original_body = original.body

    assert original.status == (
        EmailNotification.Status.PENDING
    )

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 3

    run_queue()

    original.refresh_from_db()

    assert original.recipient == "department@example.com"
    assert original.body == original_body

    assert len(get_outbox()) == 3

    for notification in EmailNotification.objects.filter(
        ticket=ticket,
    ):
        assert_notification_delivered(notification)


def test_multiple_transfers_full_delivery(
    ticket,
    department,
    manager,
    target_department,
    target_manager,
):
    run_queue()

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
        reason="Передача в отдел 1С",
    )

    ticket = transfer_for_integration(
        ticket,
        actor=target_manager,
        destination=department,
        reason="Возврат в первоначальный отдел",
    )

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
        reason="Повторная передача в отдел 1С",
    )

    assert get_transfer_notifications(ticket).count() == 6

    run_queue()

    notifications = list(
        EmailNotification.objects.filter(
            ticket=ticket,
        ).order_by("pk")
    )

    assert len(notifications) == 7
    assert len(get_outbox()) == 7

    assert len({
        get_notification_message_id(item)
        for item in notifications
    }) == 7

    for notification in notifications:
        assert_notification_delivered(notification)

    department_notifications = list(
        EmailNotification.objects.filter(
            ticket=ticket,
            event=(
                EmailNotification.Event
                .TICKET_TRANSFERRED_DEPARTMENT
            ),
        ).order_by("pk")
    )

    assert [
        item.recipient
        for item in department_notifications
    ] == [
        "1c@example.com",
        "department@example.com",
        "1c@example.com",
    ]

    run_queue()

    assert len(get_outbox()) == 7


@pytest.mark.parametrize(
    "failed_event",
    TRANSFER_EVENTS,
)
def test_transfer_notification_retry_is_independent(
    ticket,
    manager,
    target_department,
    failed_event,
):
    run_queue()

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    failed = get_notification(
        ticket,
        failed_event,
    )

    successful = (
        get_transfer_notifications(ticket)
        .exclude(pk=failed.pk)
        .get()
    )

    failed_message_id = (
        get_notification_message_id(failed)
    )

    captured_ids = []

    original_send = mail.EmailMessage.send

    def selective_send(message, *args, **kwargs):
        message_id = message.extra_headers["Message-ID"]

        if message_id == failed_message_id:
            captured_ids.append(message_id)

            if len(captured_ids) == 1:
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

        failed.refresh_from_db()

        assert (
            failed.status
            == EmailNotification.Status.RETRY
        )

        assert failed.attempts == 1
        assert failed.sent_at is None
        assert failed.next_attempt_at is not None
        assert failed.processing_token is None
        assert failed.last_error

        assert_notification_delivered(successful)

        assert len(get_outbox()) == 2

        # Срок повторной попытки ещё не наступил.
        run_queue()

        failed.refresh_from_db()

        assert failed.attempts == 1
        assert len(captured_ids) == 1

        # Имитируем наступление срока повторной попытки.
        make_notification_ready(failed)

        run_queue()

    assert_notification_delivered(
        failed,
        attempts=2,
    )

    assert_notification_delivered(successful)

    assert captured_ids == [
        failed_message_id,
        failed_message_id,
    ]

    assert len(get_outbox()) == 3

    run_queue()

    assert len(get_outbox()) == 3


@pytest.mark.parametrize(
    "missing_recipient",
    ["author", "department"],
)
def test_transfer_delivery_with_missing_recipient(
    ticket,
    author,
    manager,
    target_department,
    missing_recipient,
):
    run_queue()

    if missing_recipient == "author":
        get_user_model().objects.filter(
            pk=author.pk,
        ).update(
            email="",
        )

        skipped_event = (
            EmailNotification.Event
            .TICKET_TRANSFERRED_AUTHOR
        )

    else:
        Department.objects.filter(
            pk=target_department.pk,
        ).update(
            notification_email="",
        )

        skipped_event = (
            EmailNotification.Event
            .TICKET_TRANSFERRED_DEPARTMENT
        )

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    skipped = get_notification(
        ticket,
        skipped_event,
    )

    successful = (
        get_transfer_notifications(ticket)
        .exclude(pk=skipped.pk)
        .get()
    )

    run_queue()

    skipped.refresh_from_db()

    assert (
        skipped.status
        == EmailNotification.Status.SKIPPED
    )

    assert skipped.attempts == 0
    assert skipped.sent_at is None
    assert skipped.next_attempt_at is None
    assert skipped.last_error

    assert_notification_delivered(successful)

    assert len(get_outbox()) == 2


def test_transfer_notification_worker_recovery(
    ticket,
    manager,
    target_department,
):
    run_queue()

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    claimed = claim_next_notification()

    assert claimed is not None
    assert claimed.ticket_id == ticket.pk
    assert claimed.event in TRANSFER_EVENTS

    assert claimed.status == (
        EmailNotification.Status.PROCESSING
    )

    another = (
        get_transfer_notifications(ticket)
        .exclude(pk=claimed.pk)
        .get()
    )

    # Имитируем зависание обработчика.
    EmailNotification.objects.filter(
        pk=claimed.pk,
    ).update(
        processing_started_at=(
            timezone.now()
            - timedelta(seconds=301)
        ),
    )

    run_queue()

    claimed.refresh_from_db()

    assert (
        claimed.status
        == EmailNotification.Status.RETRY
    )

    assert claimed.processing_token is None
    assert claimed.processing_started_at is None

    assert_notification_delivered(another)

    assert len(get_outbox()) == 2

    make_notification_ready(claimed)

    run_queue()

    assert_notification_delivered(
        claimed,
        attempts=2,
    )

    assert len(get_outbox()) == 3


def test_transfer_notifications_dry_run_and_limit(
    ticket,
    manager,
    target_department,
):
    run_queue()

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    before = list(
        get_transfer_notifications(ticket)
        .order_by("pk")
        .values()
    )

    run_queue(dry_run=True)

    after = list(
        get_transfer_notifications(ticket)
        .order_by("pk")
        .values()
    )

    assert before == after
    assert len(get_outbox()) == 1

    run_queue(limit=1)

    assert get_transfer_notifications(ticket).filter(
        status=EmailNotification.Status.SENT,
    ).count() == 1

    assert get_transfer_notifications(ticket).filter(
        status=EmailNotification.Status.PENDING,
    ).count() == 1

    assert len(get_outbox()) == 2

    run_queue(limit=1)

    assert get_transfer_notifications(ticket).filter(
        status=EmailNotification.Status.SENT,
    ).count() == 2

    assert len(get_outbox()) == 3


def test_transfer_rollback_prevents_delivery(
    ticket,
    department,
    manager,
    target_department,
):
    run_queue()

    with pytest.raises(
        RuntimeError,
        match="Simulated transaction rollback",
    ):
        with transaction.atomic():
            transfer_for_integration(
                ticket,
                actor=manager,
                destination=target_department,
            )

            assert (
                get_transfer_notifications(ticket)
                .count() == 2
            )

            raise RuntimeError(
                "Simulated transaction rollback"
            )

    ticket.refresh_from_db()

    assert ticket.department_id == department.pk
    assert ticket.status == Ticket.Status.CREATED

    assert not get_transfer_notifications(ticket).exists()

    assert (
        get_ticket_transfer_revision(ticket.pk)
        == 0
    )

    run_queue()

    assert len(get_outbox()) == 1


@pytest.mark.parametrize(
    "result",
    ["completed", "rejected"],
)
def test_transferred_ticket_final_result_delivery(
    ticket,
    manager,
    target_department,
    target_manager,
    target_executor,
    result,
):
    run_queue()

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    run_queue()

    assert len(get_outbox()) == 3

    if result == "completed":
        take_ticket(
            ticket_id=ticket.pk,
            actor=target_executor,
        )

        comment = "Проблема в 1С устранена."

        complete_ticket(
            ticket_id=ticket.pk,
            actor=target_executor,
            comment=comment,
        )

        expected_event = (
            EmailNotification.Event.TICKET_COMPLETED
        )

        expected_status = Ticket.Status.COMPLETED
        expected_text = comment

    else:
        reason = "Недостаточно исходных данных."

        reject_ticket(
            ticket_id=ticket.pk,
            actor=target_manager,
            reason=reason,
        )

        expected_event = (
            EmailNotification.Event.TICKET_REJECTED
        )

        expected_status = Ticket.Status.REJECTED
        expected_text = reason

    ticket.refresh_from_db()

    assert ticket.status == expected_status

    notification = get_notification(
        ticket,
        expected_event,
    )

    run_queue()

    assert_notification_delivered(notification)

    assert notification.recipient == "author@example.com"
    assert expected_text in notification.body
    assert target_department.name in notification.body

    assert EmailNotification.objects.filter(
        ticket=ticket,
    ).count() == 4

    assert len(get_outbox()) == 4


def test_transfer_notifications_through_activesync(
    ticket,
    manager,
    target_department,
    settings,
):
    # Первоначальное уведомление отправляем
    # через тестовый locmem backend.
    run_queue()

    ticket = transfer_for_integration(
        ticket,
        actor=manager,
        destination=target_department,
    )

    settings.EMAIL_BACKEND = (
        "apps.notifications.backends.activesync."
        "ActiveSyncEmailBackend"
    )

    settings.DEFAULT_FROM_EMAIL = (
        "Leovit Portal <cpservice@example.com>"
    )

    settings.ACTIVESYNC_URL = (
        "https://mail.example.com/"
        "Microsoft-Server-ActiveSync"
    )

    settings.ACTIVESYNC_USERNAME = r"DOMAIN\cpservice"
    settings.ACTIVESYNC_PASSWORD = "test-password"
    settings.ACTIVESYNC_SENDER_EMAIL = "cpservice@example.com"
    settings.ACTIVESYNC_PROTOCOL_VERSION = "12.1"
    settings.ACTIVESYNC_DEVICE_ID = "PortalTest001"
    settings.ACTIVESYNC_DEVICE_TYPE = "LeovitPortal"
    settings.ACTIVESYNC_TIMEOUT = 30
    settings.ACTIVESYNC_SAVE_IN_SENT = False

    with patch(
        "apps.notifications.backends.activesync."
        "urllib.request.build_opener",
    ) as builder:

        opener = builder.return_value

        response = MagicMock()
        response.status = 200
        response.read.return_value = b""

        opener.open.return_value.__enter__.return_value = (
            response
        )

        run_queue()

        calls = opener.open.call_args_list

    assert len(calls) == 2

    messages = {}

    for call in calls:
        request = call.args[0]

        assert request.get_method() == "POST"

        headers = {
            key.lower(): value
            for key, value in request.header_items()
        }

        assert (
            headers["ms-asprotocolversion"]
            == "12.1"
        )

        assert (
            headers["content-type"]
            == "message/rfc822"
        )

        message = BytesParser(
            policy=policy.default,
        ).parsebytes(request.data)

        messages[str(message["Message-ID"])] = message

    assert len(messages) == 2

    for notification in get_transfer_notifications(ticket):
        notification.refresh_from_db()

        assert (
            notification.status
            == EmailNotification.Status.SENT
        )

        assert notification.attempts == 1
        assert notification.sent_at is not None
        assert notification.processing_token is None

        message_id = get_notification_message_id(
            notification,
        )

        message = messages[message_id]

        assert str(message["To"]) == notification.recipient

        assert (
            str(message["Subject"])
            == notification.subject
        )

        assert (
            "cpservice@example.com"
            in str(message["From"])
        )

        actual_body = (
            message.get_content()
            .replace("\r\n", "\n")
            .rstrip("\n")
        )

        assert actual_body == notification.body.rstrip("\n")

    assert {
        str(message["To"])
        for message in messages.values()
    } == {
        "author@example.com",
        "1c@example.com",
    }
    