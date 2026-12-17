
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.tickets.models import (
    Ticket,
    TicketDepartmentTransferHistory,
)

from .models import EmailNotification


def normalize_recipient(email):
    return (email or "").strip()


def get_ticket_url(ticket):
    path = reverse(
        "tickets:detail",
        kwargs={"number": ticket.number},
    )
    return f"{settings.PORTAL_BASE_URL.rstrip('/')}{path}"


def get_ticket_author_name(ticket):
    return str(ticket.author)


def get_creation_email_content(ticket):
    subject = f"Leovit — новая заявка №{ticket.number}"

    due_date = (
        ticket.due_date.strftime("%d.%m.%Y")
        if ticket.due_date
        else "Не указан"
    )

    body = "\n".join(
        [
            "В корпоративном портале создана новая заявка.",
            "",
            f"Номер: №{ticket.number}",
            f"Название: {ticket.title}",
            f"Подразделение: {ticket.department.name}",
            f"Автор: {get_ticket_author_name(ticket)}",
            f"Срок выполнения: {due_date}",
            "",
            "Открыть заявку:",
            get_ticket_url(ticket),
            "",
            "Это автоматическое уведомление.",
        ]
    )

    return subject, body


@transaction.atomic
def enqueue_ticket_created_notification(*, ticket_id):
    """
    Создаёт уведомление о новой заявке.

    Повторный вызов для той же заявки не создаёт
    дополнительную запись.
    """
    ticket = (
        Ticket.objects
        .select_related("department", "author")
        .get(pk=ticket_id)
    )

    recipient = normalize_recipient(
        ticket.department.notification_email
    )

    reason = ""

    if not recipient:
        reason = (
            "Email для уведомлений "
            "ответственного подразделения не указан."
        )
    else:
        try:
            validate_email(recipient)
        except ValidationError:
            reason = (
                "У ответственного подразделения "
                "указан некорректный email."
            )

    if reason:
        recipient = ""

    subject, body = get_creation_email_content(ticket)

    is_skipped = bool(reason)

    notification, created = (
        EmailNotification.objects.get_or_create(
            deduplication_key=f"ticket:{ticket.pk}:created",
            defaults={
                "ticket": ticket,
                "ticket_number": ticket.number,
                "event": (
                    EmailNotification.Event.TICKET_CREATED
                ),
                "recipient": recipient,
                "subject": subject,
                "body": body,
                "status": (
                    EmailNotification.Status.SKIPPED
                    if is_skipped
                    else EmailNotification.Status.PENDING
                ),
                "next_attempt_at": (
                    None if is_skipped else timezone.now()
                ),
                "last_error": reason,
            },
        )
    )

    return notification, created



def get_completion_email_content(
    ticket,
    *,
    actor,
    comment="",
):
    """
    Формирует тему и текст уведомления
    об исполнении заявки.
    """
    subject = (
        f"Leovit — заявка №{ticket.number} исполнена"
    )

    assignee_name = (
        str(ticket.assignee)
        if ticket.assignee_id is not None
        else "Не указан"
    )

    completed_at = (
        timezone.localtime(
            ticket.completed_at
        ).strftime("%d.%m.%Y %H:%M")
        if ticket.completed_at
        else "Не указана"
    )

    result = (
        (comment or "").strip()
        or "Комментарий не указан."
    )

    body = "\n".join(
        [
            "Ваша заявка в корпоративном портале исполнена.",
            "",
            f"Номер: №{ticket.number}",
            f"Название: {ticket.title}",
            f"Подразделение: {ticket.department.name}",
            "Статус: Исполнена",
            f"Исполнитель: {assignee_name}",
            f"Завершил заявку: {actor}",
            f"Дата исполнения: {completed_at}",
            "",
            "Результат выполнения:",
            result,
            "",
            "Открыть заявку:",
            get_ticket_url(ticket),
            "",
            "Это автоматическое уведомление.",
        ]
    )

    return subject, body



@transaction.atomic
def enqueue_ticket_completed_notification(
    *,
    ticket_id,
    actor,
    comment="",
):
    """
    Создаёт уведомление автору об исполнении заявки.

    Повторный вызов не создаёт дубликат.
    """
    ticket = (
        Ticket.objects
        .select_related(
            "department",
            "author",
            "assignee",
        )
        .get(pk=ticket_id)
    )

    if ticket.status != Ticket.Status.COMPLETED:
        raise ValidationError(
            "Уведомление об исполнении можно создать "
            "только для исполненной заявки."
        )

    recipient = normalize_recipient(
        ticket.author.email
    )

    reason = ""

    if not recipient:
        reason = "Email автора заявки не указан."
    else:
        try:
            validate_email(recipient)
        except ValidationError:
            reason = (
                "У автора заявки указан "
                "некорректный email."
            )

    if reason:
        recipient = ""

    subject, body = get_completion_email_content(
        ticket,
        actor=actor,
        comment=comment,
    )

    is_skipped = bool(reason)

    notification, created = (
        EmailNotification.objects.get_or_create(
            deduplication_key=(
                f"ticket:{ticket.pk}:completed"
            ),
            defaults={
                "ticket": ticket,
                "ticket_number": ticket.number,
                "event": (
                    EmailNotification.Event.TICKET_COMPLETED
                ),
                "recipient": recipient,
                "subject": subject,
                "body": body,
                "status": (
                    EmailNotification.Status.SKIPPED
                    if is_skipped
                    else EmailNotification.Status.PENDING
                ),
                "next_attempt_at": (
                    None
                    if is_skipped
                    else timezone.now()
                ),
                "last_error": reason,
            },
        )
    )

    return notification, created



def get_rejection_email_content(
    ticket,
    *,
    actor,
    reason,
):
    """
    Формирует тему и текст уведомления
    об отклонении заявки.
    """
    subject = (
        f"Leovit — заявка №{ticket.number} отклонена"
    )

    body = "\n".join(
        [
            "Ваша заявка в корпоративном портале отклонена.",
            "",
            f"Номер: №{ticket.number}",
            f"Название: {ticket.title}",
            f"Подразделение: {ticket.department.name}",
            "Статус: Отклонена",
            f"Отклонил заявку: {actor}",
            "",
            "Причина отклонения:",
            reason,
            "",
            "Открыть заявку:",
            get_ticket_url(ticket),
            "",
            "Это автоматическое уведомление.",
        ]
    )

    return subject, body



@transaction.atomic
def enqueue_ticket_rejected_notification(
    *,
    ticket_id,
    actor,
    reason,
):
    """
    Создаёт уведомление автору об отклонении заявки.

    Повторный вызов не создаёт дубликат.
    """
    ticket = (
        Ticket.objects
        .select_related(
            "department",
            "author",
        )
        .get(pk=ticket_id)
    )

    if ticket.status != Ticket.Status.REJECTED:
        raise ValidationError(
            "Уведомление об отклонении можно создать "
            "только для отклонённой заявки."
        )

    reason = (reason or "").strip()

    if not reason:
        raise ValidationError(
            "Необходимо указать причину отклонения заявки."
        )

    recipient = normalize_recipient(
        ticket.author.email
    )

    skip_reason = ""

    if not recipient:
        skip_reason = (
            "Email автора заявки не указан."
        )
    else:
        try:
            validate_email(recipient)
        except ValidationError:
            skip_reason = (
                "У автора заявки указан "
                "некорректный email."
            )

    if skip_reason:
        recipient = ""

    subject, body = get_rejection_email_content(
        ticket,
        actor=actor,
        reason=reason,
    )

    is_skipped = bool(skip_reason)

    notification, created = (
        EmailNotification.objects.get_or_create(
            deduplication_key=(
                f"ticket:{ticket.pk}:rejected"
            ),
            defaults={
                "ticket": ticket,
                "ticket_number": ticket.number,
                "event": (
                    EmailNotification.Event.TICKET_REJECTED
                ),
                "recipient": recipient,
                "subject": subject,
                "body": body,
                "status": (
                    EmailNotification.Status.SKIPPED
                    if is_skipped
                    else EmailNotification.Status.PENDING
                ),
                "next_attempt_at": (
                    None
                    if is_skipped
                    else timezone.now()
                ),
                "last_error": skip_reason,
            },
        )
    )

    return notification, created


def get_transfer_author_email_content(transfer):
    """
    Формирует тему и текст уведомления автору
    о переадресации заявки.

    Информация о подразделениях берётся
    из конкретной записи истории переадресации,
    а не из текущего состояния заявки.
    """
    ticket = transfer.ticket

    transferred_at = timezone.localtime(
        transfer.created_at,
    ).strftime("%d.%m.%Y %H:%M")

    subject = (
        f"Leovit — заявка №{ticket.number} переадресована"
    )

    body = "\n".join(
        [
            (
                "Ваша заявка в корпоративном портале "
                "передана в другое подразделение."
            ),
            "",
            f"Номер: №{ticket.number}",
            f"Название: {ticket.title}",
            (
                "Предыдущее подразделение: "
                f"{transfer.old_department.name}"
            ),
            (
                "Новое подразделение: "
                f"{transfer.new_department.name}"
            ),
            "Статус после переадресации: Создана",
            (
                "Переадресовал заявку: "
                f"{transfer.transferred_by}"
            ),
            f"Дата переадресации: {transferred_at}",
            "",
            "Причина переадресации:",
            transfer.reason,
            "",
            "Срок выполнения при переадресации сохранён.",
            "",
            "Открыть заявку:",
            get_ticket_url(ticket),
            "",
            "Это автоматическое уведомление.",
        ]
    )

    return subject, body


@transaction.atomic
def enqueue_ticket_transferred_author_notification(
    *,
    transfer_id,
):
    """
    Создаёт уведомление автору о переадресации заявки.

    Каждая запись истории переадресации соответствует
    отдельному уведомлению.

    Повторный вызов для одной записи истории
    не создаёт дубликат.
    """
    transfer = (
        TicketDepartmentTransferHistory.objects
        .select_related(
            "ticket__author",
            "old_department",
            "new_department",
            "transferred_by",
        )
        .get(pk=transfer_id)
    )

    ticket = transfer.ticket

    recipient = normalize_recipient(
        ticket.author.email,
    )

    skip_reason = ""

    if not recipient:
        skip_reason = (
            "Email автора заявки не указан."
        )
    else:
        try:
            validate_email(recipient)

        except ValidationError:
            skip_reason = (
                "У автора заявки указан "
                "некорректный email."
            )

    if skip_reason:
        recipient = ""

    subject, body = get_transfer_author_email_content(
        transfer,
    )

    is_skipped = bool(skip_reason)

    notification, created = (
        EmailNotification.objects.get_or_create(
            deduplication_key=(
                f"ticket:{ticket.pk}:"
                f"transfer:{transfer.pk}:author"
            ),
            defaults={
                "ticket": ticket,
                "ticket_number": ticket.number,
                "event": (
                    EmailNotification.Event
                    .TICKET_TRANSFERRED_AUTHOR
                ),
                "recipient": recipient,
                "subject": subject,
                "body": body,
                "status": (
                    EmailNotification.Status.SKIPPED
                    if is_skipped
                    else EmailNotification.Status.PENDING
                ),
                "next_attempt_at": (
                    None
                    if is_skipped
                    else timezone.now()
                ),
                "last_error": skip_reason,
            },
        )
    )

    return notification, created


def get_transfer_department_email_content(transfer):
    """
    Формирует уведомление новому подразделению
    о поступлении переадресованной заявки.
    """
    ticket = transfer.ticket

    due_date = (
        ticket.due_date.strftime("%d.%m.%Y")
        if ticket.due_date
        else "Не указан"
    )

    transferred_at = timezone.localtime(
        transfer.created_at,
    ).strftime("%d.%m.%Y %H:%M")

    subject = (
        f"Leovit — в ваш отдел передана "
        f"заявка №{ticket.number}"
    )

    body = "\n".join(
        [
            (
                "В ваше подразделение переадресована "
                "заявка из другого подразделения."
            ),
            "",
            f"Номер: №{ticket.number}",
            f"Название: {ticket.title}",
            f"Автор: {get_ticket_author_name(ticket)}",
            (
                "Предыдущее подразделение: "
                f"{transfer.old_department.name}"
            ),
            (
                "Новое подразделение: "
                f"{transfer.new_department.name}"
            ),
            "Статус после переадресации: Создана",
            (
                "Переадресовал заявку: "
                f"{transfer.transferred_by}"
            ),
            f"Дата переадресации: {transferred_at}",
            f"Срок выполнения: {due_date}",
            "",
            "Причина переадресации:",
            transfer.reason,
            "",
            "Открыть заявку:",
            get_ticket_url(ticket),
            "",
            "Это автоматическое уведомление.",
        ]
    )

    return subject, body


@transaction.atomic
def enqueue_ticket_transferred_department_notification(
    *,
    transfer_id,
):
    """
    Создаёт уведомление новому подразделению
    о переадресации заявки.

    Для каждой записи истории переадресации
    создаётся отдельное уведомление.

    Повторный вызов для той же записи истории
    не создаёт дубликат.
    """
    transfer = (
        TicketDepartmentTransferHistory.objects
        .select_related(
            "ticket__author",
            "old_department",
            "new_department",
            "transferred_by",
        )
        .get(pk=transfer_id)
    )

    ticket = transfer.ticket

    recipient = normalize_recipient(
        transfer.new_department.notification_email,
    )

    skip_reason = ""

    if not recipient:
        skip_reason = (
            "Email для уведомлений нового "
            "подразделения не указан."
        )
    else:
        try:
            validate_email(recipient)

        except ValidationError:
            skip_reason = (
                "У нового подразделения указан "
                "некорректный email."
            )

    if skip_reason:
        recipient = ""

    subject, body = (
        get_transfer_department_email_content(
            transfer,
        )
    )

    is_skipped = bool(skip_reason)

    notification, created = (
        EmailNotification.objects.get_or_create(
            deduplication_key=(
                f"ticket:{ticket.pk}:"
                f"transfer:{transfer.pk}:department"
            ),
            defaults={
                "ticket": ticket,
                "ticket_number": ticket.number,
                "event": (
                    EmailNotification.Event
                    .TICKET_TRANSFERRED_DEPARTMENT
                ),
                "recipient": recipient,
                "subject": subject,
                "body": body,
                "status": (
                    EmailNotification.Status.SKIPPED
                    if is_skipped
                    else EmailNotification.Status.PENDING
                ),
                "next_attempt_at": (
                    None
                    if is_skipped
                    else timezone.now()
                ),
                "last_error": skip_reason,
            },
        )
    )

    return notification, created

