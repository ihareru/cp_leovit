from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from threading import Barrier
from types import SimpleNamespace

import pytest

from django.contrib import admin
from django.contrib.auth import get_user_model
from django.contrib.auth.models import AnonymousUser
from django.core.exceptions import (
    PermissionDenied,
    ValidationError,
)
from django.db import (
    close_old_connections,
    connections,
)
from django.test import RequestFactory
from django.utils import timezone

from apps.notifications.models import EmailNotification

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.admin import TicketAdmin

from apps.tickets.attachment_services import (
    delete_ticket_attachment,
)

from apps.tickets.comment_services import (
    add_ticket_comment,
)

from apps.tickets.models import (
    Ticket,
    TicketAttachment,
    TicketComment,
    TicketCounter,
    TicketDepartmentTransferHistory,
)

from apps.tickets.services import (
    assign_ticket,
    change_ticket_due_date,
    get_ticket_transfer_revision,
    take_ticket,
    transfer_ticket,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def transfer_data(django_user_model):
    # Восстанавливаем счётчик при использовании
    # транзакционных тестов.
    TicketCounter.objects.get_or_create(
        name="tickets",
        defaults={"last_number": 0},
    )

    old_department = Department.objects.create(
        name="ИТ",
        code="service_transfer_it",
        notification_email="it@example.com",
    )

    new_department = Department.objects.create(
        name="1С",
        code="service_transfer_1c",
        notification_email="1c@example.com",
    )

    users = {}

    for name in (
        "author",
        "manager",
        "executor",
        "new_manager",
        "outsider",
    ):
        users[name] = (
            django_user_model.objects.create_user(
                username=f"service_transfer_{name}",
                email=f"transfer_{name}@example.com",
            )
        )

    admin_user = (
        django_user_model.objects.create_superuser(
            username="service_transfer_admin",
            email="transfer_admin@example.com",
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
        "admin": admin_user,
        "ticket": ticket,
        "old_department": old_department,
        "new_department": new_department,
    }


def transfer_kwargs(data, **overrides):
    """
    Формирует параметры запроса на основании
    текущего состояния объекта заявки.
    """
    ticket = data["ticket"]

    return {
        "ticket_id": ticket.pk,
        "new_department_id": (
            data["new_department"].pk
        ),
        "actor": data["manager"],
        "reason": "Вопрос относится к работе в 1С.",
        "expected_department_id": (
            ticket.department_id
        ),
        "expected_updated_at": (
            ticket.updated_at
        ),
        "expected_transfer_revision": (
            get_ticket_transfer_revision(ticket.pk)
        ),
        **overrides,
    }


def perform_transfer(data, **overrides):
    return transfer_ticket(
        **transfer_kwargs(data, **overrides),
    )


def test_manager_can_transfer_created_ticket(
    transfer_data,
):
    data = transfer_data

    result = perform_transfer(data)

    result.refresh_from_db()

    assert result.pk == data["ticket"].pk
    assert result.department == data["new_department"]
    assert result.status == Ticket.Status.CREATED
    assert result.assignee is None
    assert result.assigned_at is None

    history = (
        result.department_transfer_history.get()
    )

    assert (
        history.old_department
        == data["old_department"]
    )

    assert (
        history.new_department
        == data["new_department"]
    )

    assert history.old_status == Ticket.Status.CREATED
    assert history.old_assignee is None
    assert history.transferred_by == data["manager"]

    assert history.reason == (
        "Вопрос относится к работе в 1С."
    )


def test_in_progress_ticket_resets_assignee(
    transfer_data,
):
    data = transfer_data

    assign_ticket(
        ticket_id=data["ticket"].pk,
        assignee=data["executor"],
        actor=data["manager"],
    )

    data["ticket"].refresh_from_db()

    assert data["ticket"].assigned_at is not None

    result = perform_transfer(data)

    result.refresh_from_db()

    assert result.status == Ticket.Status.CREATED
    assert result.assignee is None
    assert result.assigned_at is None

    history = (
        result.department_transfer_history.get()
    )

    assert (
        history.old_status
        == Ticket.Status.IN_PROGRESS
    )

    assert history.old_assignee == data["executor"]


def test_transfer_preserves_existing_ticket_data(
    transfer_data,
):
    data = transfer_data

    ticket = data["ticket"]

    assign_ticket(
        ticket_id=ticket.pk,
        assignee=data["executor"],
        actor=data["manager"],
    )

    change_ticket_due_date(
        ticket=ticket,
        new_due_date=(
            ticket.due_date
            + timedelta(days=3)
        ),
        changed_by=data["manager"],
        reason="Дополнительные работы.",
    )

    ticket.refresh_from_db()

    comment = TicketComment.objects.create(
        ticket=ticket,
        author=data["executor"],
        text="Выполнена первоначальная проверка.",
    )

    attachment = TicketAttachment.objects.create(
        ticket=ticket,
        uploaded_by=data["executor"],
        file="tickets/transfer-test.txt",
        original_name="transfer-test.txt",
        size=100,
    )

    original_data = {
        "number": ticket.number,
        "author_id": ticket.author_id,
        "title": ticket.title,
        "description": ticket.description,
        "created_at": ticket.created_at,
        "requested_due_date": (
            ticket.requested_due_date
        ),
        "due_date": ticket.due_date,
    }

    action_history_ids = list(
        ticket.action_history
        .values_list("pk", flat=True)
    )

    due_date_history_ids = list(
        ticket.due_date_history
        .values_list("pk", flat=True)
    )

    result = perform_transfer(data)

    result.refresh_from_db()

    for field, value in original_data.items():
        assert getattr(result, field) == value

    assert result.comments.filter(
        pk=comment.pk,
    ).exists()

    assert result.attachments.filter(
        pk=attachment.pk,
        deleted_at__isnull=True,
    ).exists()

    assert list(
        result.action_history
        .values_list("pk", flat=True)
    ) == action_history_ids

    assert list(
        result.due_date_history
        .values_list("pk", flat=True)
    ) == due_date_history_ids


def test_admin_can_transfer_from_inactive_department(
    transfer_data,
):
    data = transfer_data

    department = data["old_department"]

    department.is_active = False
    department.save(update_fields=["is_active"])

    result = perform_transfer(
        data,
        actor=data["admin"],
    )

    assert result.department == data["new_department"]


@pytest.mark.parametrize(
    "role",
    [
        "author",
        "executor",
        "new_manager",
        "outsider",
        "anonymous",
    ],
)
def test_unauthorized_user_cannot_transfer(
    transfer_data,
    role,
):
    data = transfer_data

    actor = (
        AnonymousUser()
        if role == "anonymous"
        else data[role]
    )

    with pytest.raises(PermissionDenied):
        perform_transfer(
            data,
            actor=actor,
        )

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
def test_closed_ticket_cannot_be_transferred(
    transfer_data,
    status,
):
    data = transfer_data

    ticket = data["ticket"]

    ticket.status = status

    ticket.save(
        update_fields=[
            "status",
            "updated_at",
        ],
    )

    with pytest.raises(ValidationError):
        perform_transfer(data)

    ticket.refresh_from_db()

    assert ticket.status == status
    assert not (
        ticket.department_transfer_history.exists()
    )


@pytest.mark.parametrize(
    "destination",
    [
        "same",
        "inactive",
        "missing",
    ],
)
def test_invalid_destination_is_rejected(
    transfer_data,
    destination,
):
    data = transfer_data

    if destination == "same":
        department_id = data["old_department"].pk

    elif destination == "inactive":
        department = data["new_department"]

        department.is_active = False
        department.save(update_fields=["is_active"])

        department_id = department.pk

    else:
        department_id = (
            data["new_department"].pk + 1000000
        )

    with pytest.raises(ValidationError):
        perform_transfer(
            data,
            new_department_id=department_id,
        )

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
    "reason",
    [
        "",
        "   ",
        None,
        "А" * 2001,
    ],
)
def test_invalid_reason_is_rejected(
    transfer_data,
    reason,
):
    with pytest.raises(ValidationError):
        perform_transfer(
            transfer_data,
            reason=reason,
        )

    ticket = transfer_data["ticket"]
    ticket.refresh_from_db()

    assert (
        ticket.department
        == transfer_data["old_department"]
    )

    assert not (
        ticket.department_transfer_history.exists()
    )


def test_reason_is_normalized_and_max_length_allowed(
    transfer_data,
):
    reason = "А" * 2000

    result = perform_transfer(
        transfer_data,
        reason=f"  {reason}  ",
    )

    history = (
        result.department_transfer_history.get()
    )

    assert history.reason == reason
    assert len(history.reason) == 2000


def test_stale_updated_at_is_rejected(
    transfer_data,
):
    data = transfer_data

    params = transfer_kwargs(data)

    change_ticket_due_date(
        ticket=data["ticket"],
        new_due_date=(
            data["ticket"].due_date
            + timedelta(days=1)
        ),
        changed_by=data["manager"],
        reason="Изменение срока.",
    )

    with pytest.raises(
        ValidationError,
        match="Заявка была изменена",
    ):
        transfer_ticket(**params)

    assert not (
        data["ticket"]
        .department_transfer_history.exists()
    )


def test_repeated_submission_is_rejected(
    transfer_data,
):
    data = transfer_data

    params = transfer_kwargs(
        data,
        actor=data["admin"],
    )

    transfer_ticket(**params)

    with pytest.raises(
        ValidationError,
        match="Заявка была изменена",
    ):
        transfer_ticket(**params)

    assert (
        data["ticket"]
        .department_transfer_history.count()
        == 1
    )


def test_multiple_transfers_and_stale_original_request(
    transfer_data,
):
    data = transfer_data

    original_params = transfer_kwargs(
        data,
        actor=data["admin"],
    )

    # ИТ → 1С.
    transfer_ticket(**original_params)

    data["ticket"].refresh_from_db()

    # 1С → ИТ.
    perform_transfer(
        data,
        actor=data["new_manager"],
        new_department_id=(
            data["old_department"].pk
        ),
        reason="Возврат в отдел ИТ.",
    )

    data["ticket"].refresh_from_db()

    # Даже если дата изменения совпала с исходной,
    # версия истории должна выявить старый запрос.
    Ticket.objects.filter(
        pk=data["ticket"].pk,
    ).update(
        updated_at=(
            original_params["expected_updated_at"]
        ),
    )

    data["ticket"].refresh_from_db()

    with pytest.raises(
        ValidationError,
        match="Заявка была изменена",
    ):
        transfer_ticket(**original_params)

    # Новый актуальный запрос разрешён.
    result = perform_transfer(data)

    assert result.department == data["new_department"]

    assert (
        result.department_transfer_history.count()
        == 3
    )

    transfers = list(
        result.department_transfer_history
        .order_by("pk")
        .values_list(
            "old_department_id",
            "new_department_id",
        )
    )

    old_id = data["old_department"].pk
    new_id = data["new_department"].pk

    assert transfers == [
        (old_id, new_id),
        (new_id, old_id),
        (old_id, new_id),
    ]


def test_previous_department_cannot_manage_ticket(
    transfer_data,
):
    data = transfer_data

    perform_transfer(data)

    data["ticket"].refresh_from_db()

    with pytest.raises(PermissionDenied):
        perform_transfer(
            data,
            actor=data["manager"],
            new_department_id=(
                data["old_department"].pk
            ),
        )

    with pytest.raises(PermissionDenied):
        take_ticket(
            ticket_id=data["ticket"].pk,
            actor=data["executor"],
        )

    # Руководитель нового отдела может
    # взять заявку в работу.
    result = take_ticket(
        ticket_id=data["ticket"].pk,
        actor=data["new_manager"],
    )

    assert result.assignee == data["new_manager"]

    assert (
        result.status
        == Ticket.Status.IN_PROGRESS
    )


def test_actor_deactivated_after_loading_is_rejected(
    transfer_data,
):
    data = transfer_data

    manager = data["manager"]

    assert manager.is_active

    get_user_model().objects.filter(
        pk=manager.pk,
    ).update(
        is_active=False,
    )

    # Объект manager в памяти всё ещё считает
    # пользователя активным.
    assert manager.is_active

    with pytest.raises(PermissionDenied):
        perform_transfer(data)


def test_history_failure_rolls_back_transfer(
    transfer_data,
    monkeypatch,
):
    data = transfer_data

    assign_ticket(
        ticket_id=data["ticket"].pk,
        assignee=data["executor"],
        actor=data["manager"],
    )

    ticket = data["ticket"]
    ticket.refresh_from_db()

    old_assigned_at = ticket.assigned_at
    old_updated_at = ticket.updated_at

    def fail_history_creation(*args, **kwargs):
        raise RuntimeError(
            "Ошибка сохранения истории."
        )

    monkeypatch.setattr(
        TicketDepartmentTransferHistory.objects,
        "create",
        fail_history_creation,
    )

    with pytest.raises(RuntimeError):
        perform_transfer(data)

    ticket.refresh_from_db()

    assert ticket.department == data["old_department"]
    assert ticket.status == Ticket.Status.IN_PROGRESS
    assert ticket.assignee == data["executor"]
    assert ticket.assigned_at == old_assigned_at
    assert ticket.updated_at == old_updated_at

    assert not (
        ticket.department_transfer_history.exists()
    )


def test_transfer_enqueues_notifications_without_sending(
    transfer_data,
    mailoutbox,
):
    data = transfer_data

    ticket = data["ticket"]

    notifications_before = list(
        EmailNotification.objects.filter(
            ticket=ticket,
        ).order_by("pk").values_list(
            "pk",
            "event",
            "recipient",
            "status",
        )
    )

    existing_ids = [
        item[0]
        for item in notifications_before
    ]

    perform_transfer(data)

    # Существующие уведомления не изменились.
    notifications_after = list(
        EmailNotification.objects.filter(
            ticket=ticket,
            pk__in=existing_ids,
        ).order_by("pk").values_list(
            "pk",
            "event",
            "recipient",
            "status",
        )
    )

    assert notifications_after == notifications_before

    # Появилось ровно два новых уведомления.
    new_notifications = list(
        EmailNotification.objects
        .filter(ticket=ticket)
        .exclude(pk__in=existing_ids)
    )

    assert len(new_notifications) == 2

    by_event = {
        item.event: item
        for item in new_notifications
    }

    assert set(by_event) == {
        EmailNotification.Event.TICKET_TRANSFERRED_AUTHOR,
        EmailNotification.Event.TICKET_TRANSFERRED_DEPARTMENT,
    }

    author_notification = by_event[
        EmailNotification.Event.TICKET_TRANSFERRED_AUTHOR
    ]

    department_notification = by_event[
        EmailNotification.Event.TICKET_TRANSFERRED_DEPARTMENT
    ]

    assert (
        author_notification.recipient
        == data["author"].email
    )

    assert (
        author_notification.status
        == EmailNotification.Status.PENDING
    )

    for notification in (
        author_notification,
        department_notification,
    ):
        assert notification.attempts == 0
        assert notification.sent_at is None

    assert len(mailoutbox) == 0


def test_stale_admin_save_does_not_overwrite_transfer(
    transfer_data,
):
    data = transfer_data

    stale_ticket = Ticket.objects.get(
        pk=data["ticket"].pk,
    )

    perform_transfer(data)

    stale_ticket.title = "Обновлённое название заявки"

    model_admin = TicketAdmin(
        Ticket,
        admin.site,
    )

    request = RequestFactory().post("/admin/")
    request.user = data["admin"]

    form = SimpleNamespace(
        changed_data=["title"],
    )

    model_admin.save_model(
        request,
        stale_ticket,
        form,
        change=True,
    )

    stale_ticket.refresh_from_db()

    assert stale_ticket.title == (
        "Обновлённое название заявки"
    )

    assert (
        stale_ticket.department
        == data["new_department"]
    )

    assert (
        stale_ticket.department_transfer_history.count()
        == 1
    )


def test_comment_permission_rechecked_after_transfer(
    transfer_data,
    monkeypatch,
):
    data = transfer_data

    ticket = data["ticket"]

    perform_transfer(data)

    # Имитируем успешную первоначальную
    # проверку видимости до переадресации.
    monkeypatch.setattr(
        "apps.tickets.comment_services.get_visible_tickets",
        lambda user: Ticket.objects.filter(
            pk=ticket.pk,
        ),
    )

    with pytest.raises(PermissionDenied):
        add_ticket_comment(
            ticket_id=ticket.pk,
            actor=data["executor"],
            text="Комментарий предыдущего отдела.",
        )

    assert not ticket.comments.exists()


def test_attachment_permission_rechecked_after_transfer(
    transfer_data,
    monkeypatch,
):
    data = transfer_data

    ticket = data["ticket"]

    attachment = TicketAttachment.objects.create(
        ticket=ticket,
        uploaded_by=data["executor"],
        file="tickets/old-department.txt",
        original_name="old-department.txt",
        size=100,
    )

    perform_transfer(data)

    # Имитируем первоначальную проверку,
    # выполненную до смены отдела.
    monkeypatch.setattr(
        "apps.tickets.attachment_services.get_visible_tickets",
        lambda user: Ticket.objects.filter(
            pk=ticket.pk,
        ),
    )

    with pytest.raises(PermissionDenied):
        delete_ticket_attachment(
            ticket_id=ticket.pk,
            attachment_id=attachment.pk,
            actor=data["executor"],
        )

    attachment.refresh_from_db()

    assert attachment.deleted_at is None
    assert attachment.deleted_by is None


def transfer_in_separate_connection(
    params,
    actor_id,
    barrier,
):
    """
    Выполняет переадресацию в отдельном потоке
    через независимое соединение PostgreSQL.
    """
    close_old_connections()

    try:
        with connections["default"].cursor() as cursor:
            cursor.execute(
                "SET lock_timeout = '5s'"
            )

            cursor.execute(
                "SET statement_timeout = '10s'"
            )

        actor = get_user_model().objects.get(
            pk=actor_id,
        )

        barrier.wait(timeout=5)

        try:
            transfer_ticket(
                **params,
                actor=actor,
            )

        except ValidationError as exc:
            assert (
                "Заявка была изменена"
                in str(exc)
            )

            return "stale"

        return "transferred"

    finally:
        connections.close_all()


@pytest.mark.django_db(transaction=True)
def test_parallel_transfers_from_same_snapshot(
    transfer_data,
):
    data = transfer_data

    if connections["default"].vendor != "postgresql":
        pytest.skip(
            "Тест блокировок требует PostgreSQL."
        )

    params = transfer_kwargs(
        data,
        actor=data["admin"],
    )

    actor_id = params.pop("actor").pk

    barrier = Barrier(2)

    with ThreadPoolExecutor(max_workers=2) as pool:
        first_future = pool.submit(
            transfer_in_separate_connection,
            params,
            actor_id,
            barrier,
        )

        second_future = pool.submit(
            transfer_in_separate_connection,
            params,
            actor_id,
            barrier,
        )

        results = [
            first_future.result(timeout=20),
            second_future.result(timeout=20),
        ]

    assert results.count("transferred") == 1
    assert results.count("stale") == 1

    ticket = data["ticket"]
    ticket.refresh_from_db()

    assert ticket.department == data["new_department"]

    assert (
        ticket.department_transfer_history.count()
        == 1
    )
