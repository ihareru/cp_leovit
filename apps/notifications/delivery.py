
import hashlib

from django.conf import settings
from django.core.mail import EmailMessage
from django.db import connection

from .models import EmailNotification


class NotificationDeliveryError(Exception):
    """
    Ошибка отправки почтового уведомления.
    """


def get_notification_message_id(notification):
    """
    Формирует постоянный Message-ID уведомления.

    При повторной попытке отправки идентификатор
    сообщения остаётся неизменным.
    """
    digest = hashlib.sha256(
        notification.deduplication_key.encode("utf-8")
    ).hexdigest()

    return f"<notification-{digest}@cp.leovit.ru>"


def build_notification_message(notification):
    """
    Формирует письмо из сохранённых данных очереди.
    """
    return EmailMessage(
        subject=notification.subject,
        body=notification.body,
        from_email=settings.DEFAULT_FROM_EMAIL,
        to=[notification.recipient],
        headers={
            "Message-ID": get_notification_message_id(
                notification
            ),
        },
    )


def send_notification(notification):
    """
    Отправляет захваченное уведомление через
    настроенный Django email backend.

    Не изменяет состояние записи в базе данных.
    """
    if connection.in_atomic_block:
        raise NotificationDeliveryError(
            "Нельзя отправлять уведомление "
            "внутри транзакции базы данных."
        )

    if (
        notification.status
        != EmailNotification.Status.PROCESSING
    ):
        raise NotificationDeliveryError(
            "Уведомление не находится "
            "в статусе PROCESSING."
        )

    if notification.processing_token is None:
        raise NotificationDeliveryError(
            "Отсутствует идентификатор обработки."
        )

    if not notification.recipient:
        raise NotificationDeliveryError(
            "Не указан получатель уведомления."
        )

    is_current_claim = EmailNotification.objects.filter(
        pk=notification.pk,
        status=EmailNotification.Status.PROCESSING,
        processing_token=notification.processing_token,
    ).exists()

    if not is_current_claim:
        raise NotificationDeliveryError(
            "Уведомление больше не принадлежит "
            "текущему обработчику."
        )

    message = build_notification_message(
        notification
    )

    sent_count = message.send(
        fail_silently=False,
    )

    if sent_count != 1:
        raise NotificationDeliveryError(
            "Почтовый backend не подтвердил "
            "отправку уведомления."
        )

    return sent_count
