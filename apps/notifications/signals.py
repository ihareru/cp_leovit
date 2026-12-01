from django.db.models.signals import post_save
from django.dispatch import receiver

from apps.tickets.models import Ticket

from .services import enqueue_ticket_created_notification


@receiver(
    post_save,
    sender=Ticket,
    dispatch_uid="notifications.ticket_created",
)
def ticket_created_notification(
    sender,
    instance,
    created,
    raw=False,
    using=None,
    **kwargs,
):
    """
    Создаёт запись уведомления при создании заявки.

    При обновлении заявки уведомление не создаётся.
    При загрузке фикстур сигнал пропускается.
    """
    if raw or not created:
        return

    enqueue_ticket_created_notification(
        ticket_id=instance.pk,
    )
