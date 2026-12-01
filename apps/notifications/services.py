
from django.conf import settings
from django.core.exceptions import ValidationError
from django.core.validators import validate_email
from django.db import transaction
from django.urls import reverse
from django.utils import timezone

from apps.tickets.models import Ticket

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
    author = ticket.author
    return author.get_full_name().strip() or author.username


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
