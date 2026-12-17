from django.db import transaction
from django.core.exceptions import PermissionDenied, ValidationError
from django.utils import timezone

from apps.organization.models import (
    Department,
    DepartmentMembership,
)
from django.contrib.auth import get_user_model
from apps.notifications.services import (
    enqueue_ticket_completed_notification,
    enqueue_ticket_rejected_notification,
    enqueue_ticket_transferred_author_notification,
    enqueue_ticket_transferred_department_notification,
)
from .permissions import (
    can_execute_department_tickets,
    can_manage_department_tickets,
    can_transfer_ticket,
    can_change_ticket_due_date,
)

from .models import (
    Ticket,
    TicketDueDateHistory,
    TicketActionHistory,
    TicketDepartmentTransferHistory,
)


@transaction.atomic
def change_ticket_due_date(
    *,
    ticket,
    new_due_date,
    changed_by,
    reason="",
):
    """
    Изменение срока выполнения заявки.

    Изменять срок может руководитель отдела
    или администратор портала.

    Каждое фактическое изменение фиксируется
    в TicketDueDateHistory.
    """

    locked_ticket = (
        Ticket.objects
        .select_for_update()
        .select_related("department")
        .get(pk=ticket.pk)
    )

    # Проверка прав отдельно от статуса: закрытая заявка для
    # уполномоченного пользователя должна давать ValidationError.
    is_manager = can_manage_department_tickets(
        changed_by,
        locked_ticket.department,
    )
    is_assigned_executor = (
        changed_by is not None
        and getattr(changed_by, "is_authenticated", False)
        and locked_ticket.assignee_id == changed_by.pk
        and can_execute_department_tickets(
            changed_by,
            locked_ticket.department,
        )
    )

    if not (is_manager or is_assigned_executor):
        raise PermissionDenied(
            "Нет прав на изменение срока заявки."
        )

    # Проверка статуса
    if locked_ticket.status not in (
        Ticket.Status.CREATED,
        Ticket.Status.IN_PROGRESS,
    ):
        raise ValidationError(
            "Нельзя изменить срок закрытой заявки."
        )

    old_due_date = locked_ticket.due_date

    # Если срок не изменился, историю не создаём
    if old_due_date == new_due_date:
        return locked_ticket

    # Причина обязательна
    reason = (reason or "").strip()

    if not reason:
        raise ValidationError(
            "Необходимо указать причину изменения срока."
        )

    locked_ticket.due_date = new_due_date

    locked_ticket.save(
        update_fields=[
            "due_date",
            "updated_at",
        ]
    )

    TicketDueDateHistory.objects.create(
        ticket=locked_ticket,
        old_due_date=old_due_date,
        new_due_date=new_due_date,
        changed_by=changed_by,
        reason=reason,
    )

    return locked_ticket

def can_be_assigned(user, department):
    """
    Пользователь может исполнять заявки отдела,
    если он активный исполнитель или руководитель
    этого отдела.
    """
    return (
        user is not None
        and user.is_authenticated
        and user.is_active
        and department.is_active
        and can_execute_department_tickets(user, department)
    )


@transaction.atomic
def take_ticket(*, ticket_id, actor):
    """
    Исполнитель или руководитель самостоятельно
    берёт свободную заявку своего отдела.
    """

    ticket = (
        Ticket.objects
        .select_for_update()
        .select_related("department")
        .get(pk=ticket_id)
    )

    if not can_be_assigned(actor, ticket.department):
        raise PermissionDenied(
            "Нет прав на принятие этой заявки."
        )

    if ticket.status != Ticket.Status.CREATED:
        raise ValidationError(
            "В работу можно взять только новую заявку."
        )

    if ticket.assignee_id is not None:
        raise ValidationError(
            "У заявки уже есть исполнитель."
        )

    ticket.assignee = actor
    ticket.status = Ticket.Status.IN_PROGRESS
    ticket.assigned_at = timezone.now()

    ticket.save(
        update_fields=[
            "assignee",
            "status",
            "assigned_at",
            "updated_at",
        ]
    )

    TicketActionHistory.objects.create(
        ticket=ticket,
        action=TicketActionHistory.Action.TAKEN,
        actor=actor,
        new_assignee=actor,
    )

    return ticket


@transaction.atomic
def assign_ticket(*, ticket_id, assignee, actor):
    """
    Руководитель назначает исполнителя.

    Допускается назначение самого руководителя.
    """

    ticket = (
        Ticket.objects
        .select_for_update()
        .select_related("department")
        .get(pk=ticket_id)
    )

    if not can_manage_department_tickets(
        actor,
        ticket.department,
    ):
        raise PermissionDenied(
            "Нет прав на назначение исполнителя."
        )

    if ticket.status not in (
        Ticket.Status.CREATED,
        Ticket.Status.IN_PROGRESS,
    ):
        raise ValidationError(
            "Нельзя назначить исполнителя "
            "для завершённой или отклонённой заявки."
        )

    if not can_be_assigned(assignee, ticket.department):
        raise ValidationError(
            "Выбранный сотрудник не является "
            "исполнителем или руководителем этого отдела."
        )

    if ticket.assignee_id == assignee.pk:
        return ticket

    previous_assignee = ticket.assignee

    ticket.assignee = assignee
    ticket.status = Ticket.Status.IN_PROGRESS
    ticket.assigned_at = timezone.now()

    ticket.save(
        update_fields=[
            "assignee",
            "status",
            "assigned_at",
            "updated_at",
        ]
    )

    TicketActionHistory.objects.create(
        ticket=ticket,
        action=(
            TicketActionHistory.Action.REASSIGNED
            if previous_assignee is not None
            else TicketActionHistory.Action.ASSIGNED
        ),
        actor=actor,
        old_assignee=previous_assignee,
        new_assignee=assignee,
    )

    return ticket



@transaction.atomic
def complete_ticket(*, ticket_id, actor, comment=""):
    ticket = (
        Ticket.objects
        .select_for_update()
        .select_related("department")
        .get(pk=ticket_id)
    )

    if not actor.is_authenticated or not actor.is_active:
        raise PermissionDenied

    can_complete = (
        ticket.assignee_id == actor.pk
        and can_execute_department_tickets(
            actor,
            ticket.department,
        )
    ) or can_manage_department_tickets(
        actor,
        ticket.department,
    )

    if not can_complete:
        raise PermissionDenied(
            "Нет прав на завершение заявки."
        )

    if ticket.status != Ticket.Status.IN_PROGRESS:
        raise ValidationError(
            "Завершить можно только заявку в работе."
        )

    if ticket.assignee_id is None:
        raise ValidationError(
            "У заявки отсутствует исполнитель."
        )

    comment = (comment or "").strip()

    ticket.status = Ticket.Status.COMPLETED
    ticket.completed_at = timezone.now()

    ticket.save(
        update_fields=[
            "status",
            "completed_at",
            "updated_at",
        ]
    )

    TicketActionHistory.objects.create(
        ticket=ticket,
        action=TicketActionHistory.Action.COMPLETED,
        actor=actor,
        comment=comment,
    )

    enqueue_ticket_completed_notification(
        ticket_id=ticket.pk,
        actor=actor,
        comment=comment,
    )

    return ticket


@transaction.atomic
def reject_ticket(*, ticket_id, actor, reason):
    ticket = (
        Ticket.objects
        .select_for_update()
        .select_related("department")
        .get(pk=ticket_id)
    )

    if not can_manage_department_tickets(
        actor, ticket.department
    ):
        raise PermissionDenied(
            "Нет прав на отклонение заявки."
        )

    reason = (reason or "").strip()

    if not reason:
        raise ValidationError(
            "Укажите причину отклонения."
        )

    if ticket.status not in (
        Ticket.Status.CREATED,
        Ticket.Status.IN_PROGRESS,
    ):
        raise ValidationError(
            "Заявка уже закрыта."
        )

    ticket.status = Ticket.Status.REJECTED

    ticket.save(
        update_fields=["status", "updated_at"]
    )

    TicketActionHistory.objects.create(
        ticket=ticket,
        action=TicketActionHistory.Action.REJECTED,
        actor=actor,
        comment=reason,
    )

    enqueue_ticket_rejected_notification(
        ticket_id=ticket.pk,
        actor=actor,
        reason=reason,
    )

    return ticket


def get_ticket_transfer_revision(ticket_id):
    """
    Возвращает идентификатор последней записи
    истории переадресаций заявки.

    Если заявка ещё не переадресовывалась,
    возвращает 0.
    """

    return (
        TicketDepartmentTransferHistory.objects
        .filter(ticket_id=ticket_id)
        .order_by("-pk")
        .values_list("pk", flat=True)
        .first()
        or 0
    )


@transaction.atomic
def transfer_ticket(
    *,
    ticket_id,
    new_department_id,
    actor,
    reason,
    expected_department_id,
    expected_updated_at,
    expected_transfer_revision,
):
    """
    Переадресовывает заявку в другой отдел.

    Операция выполняется атомарно:

    - блокируется строка заявки;
    - проверяются актуальные полномочия;
    - проверяется исходное состояние заявки;
    - проверяется новый отдел;
    - сбрасываются исполнитель и статус;
    - сохраняется история переадресации.

    При любой ошибке изменения откатываются.
    """

    # Блокируем исключительно строку заявки.
    ticket = (
        Ticket.objects
        .select_for_update()
        .get(pk=ticket_id)
    )

    # Получаем актуальное состояние пользователя
    # непосредственно из базы данных.
    if not getattr(
        actor,
        "is_authenticated",
        False,
    ):
        raise PermissionDenied(
            "Нет прав на переадресацию заявки."
        )

    current_actor = (
        get_user_model().objects
        .filter(
            pk=actor.pk,
            is_active=True,
        )
        .first()
    )

    if current_actor is None:
        raise PermissionDenied(
            "Нет прав на переадресацию заявки."
        )

    # Проверяем права и статус после получения
    # блокировки заявки.
    if not can_transfer_ticket(
        current_actor,
        ticket,
    ):
        if not can_manage_department_tickets(
            current_actor,
            ticket.department,
        ):
            raise PermissionDenied(
                "Нет прав на переадресацию заявки."
            )

        raise ValidationError(
            "Переадресовывать можно только "
            "созданные заявки и заявки в работе."
        )

    # Защита от устаревшей формы.
    current_revision = get_ticket_transfer_revision(
        ticket.pk,
    )

    if (
        ticket.department_id
        != expected_department_id
        or ticket.updated_at
        != expected_updated_at
        or current_revision
        != expected_transfer_revision
    ):
        raise ValidationError(
            "Заявка была изменена. "
            "Обновите страницу и повторите операцию."
        )

    # Проверяем причину.
    if not isinstance(reason, str):
        raise ValidationError(
            "Необходимо указать причину переадресации."
        )

    reason = reason.strip()

    if not reason:
        raise ValidationError(
            "Необходимо указать причину переадресации."
        )

    if len(reason) > 2000:
        raise ValidationError(
            "Причина переадресации не может "
            "превышать 2000 символов."
        )

    # Запрещаем переадресацию в текущий отдел.
    if new_department_id == ticket.department_id:
        raise ValidationError(
            "Новый отдел должен отличаться "
            "от текущего."
        )

    # Получаем и блокируем новый отдел,
    # не препятствуя проверкам внешних ключей.
    try:
        new_department = (
            Department.objects
            .select_for_update(no_key=True)
            .get(pk=new_department_id)
        )

    except Department.DoesNotExist:
        raise ValidationError(
            "Выбранный отдел не существует."
        )

    if not new_department.is_active:
        raise ValidationError(
            "Нельзя переадресовать заявку "
            "в неактивный отдел."
        )

    # Сохраняем исходные данные для истории.
    old_department_id = ticket.department_id
    old_assignee_id = ticket.assignee_id
    old_status = ticket.status

    # Переадресовываем заявку.
    ticket.department = new_department
    ticket.status = Ticket.Status.CREATED
    ticket.assignee = None
    ticket.assigned_at = None

    ticket.save(
        update_fields=[
            "department",
            "status",
            "assignee",
            "assigned_at",
            "updated_at",
        ],
    )

    # Фиксируем переадресацию.
    transfer_history = (
        TicketDepartmentTransferHistory.objects.create(
            ticket=ticket,
            old_department_id=old_department_id,
            new_department=new_department,
            old_assignee_id=old_assignee_id,
            old_status=old_status,
            transferred_by=current_actor,
            reason=reason,
        )
    )

    enqueue_ticket_transferred_author_notification(
        transfer_id=transfer_history.pk,
    )

    enqueue_ticket_transferred_department_notification(
        transfer_id=transfer_history.pk,
    )

    return ticket
