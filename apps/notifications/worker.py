
import logging

from enum import StrEnum

from django.db import DatabaseError, connection

from .backends.activesync import ActiveSyncError
from .delivery import (
    NotificationDeliveryError,
    send_notification,
)
from .models import EmailNotification
from .queue import (
    claim_next_notification,
    mark_notification_failed,
    mark_notification_sent,
)


logger = logging.getLogger(__name__)


class NotificationProcessingResult(StrEnum):
    EMPTY = "empty"
    SENT = "sent"
    RETRY = "retry"
    FAILED = "failed"
    LOST_CLAIM = "lost_claim"


def get_safe_delivery_error(exc):
    """
    Формирует безопасное описание ошибки.

    Не сохраняет произвольный текст исключения,
    поскольку он может содержать конфиденциальные
    данные.
    """
    if isinstance(exc, ActiveSyncError):
        message = str(exc)

        prefix = "ActiveSync HTTP error: "

        if message.startswith(prefix):
            status_code = message[len(prefix):]

            if (
                len(status_code) == 3
                and status_code.isascii()
                and status_code.isdigit()
            ):
                return (
                    f"ActiveSync HTTP error: "
                    f"{status_code}"
                )

        return "Ошибка отправки через ActiveSync."

    if isinstance(exc, TimeoutError):
        return "Превышено время ожидания почтового сервера."

    if isinstance(exc, OSError):
        return "Ошибка соединения с почтовым сервером."

    if isinstance(exc, NotificationDeliveryError):
        return (
            "Почтовый backend не подтвердил "
            "отправку или нарушены условия обработки."
        )

    return (
        "Непредвиденная ошибка отправки: "
        f"{type(exc).__name__}."
    )


def process_next_notification():
    """
    Захватывает и обрабатывает одно уведомление.

    Сетевой запрос выполняется вне транзакции
    PostgreSQL.
    """
    if (
        connection.in_atomic_block
        or not connection.get_autocommit()
    ):
        raise RuntimeError(
            "Обработчик уведомлений нельзя "
            "запускать внутри транзакции."
        )

    notification = claim_next_notification()

    if notification is None:
        return NotificationProcessingResult.EMPTY

    notification_id = notification.pk
    processing_token = notification.processing_token

    try:
        send_notification(notification)

    except DatabaseError:
        raise

    except Exception as exc:
        error = get_safe_delivery_error(exc)

        new_status = mark_notification_failed(
            notification_id=notification_id,
            processing_token=processing_token,
            error=error,
        )

        if new_status is None:
            logger.warning(
                "Notification claim lost: id=%s",
                notification_id,
            )

            return (
                NotificationProcessingResult.LOST_CLAIM
            )

        if new_status == EmailNotification.Status.RETRY:
            logger.warning(
                "Notification scheduled for retry: "
                "id=%s attempt=%s error_type=%s",
                notification_id,
                notification.attempts,
                type(exc).__name__,
            )

            return NotificationProcessingResult.RETRY

        logger.error(
            "Notification permanently failed: "
            "id=%s attempts=%s error_type=%s",
            notification_id,
            notification.attempts,
            type(exc).__name__,
        )

        return NotificationProcessingResult.FAILED

    marked = mark_notification_sent(
        notification_id=notification_id,
        processing_token=processing_token,
    )

    if not marked:
        logger.warning(
            "Notification sent but claim lost: id=%s",
            notification_id,
        )

        return NotificationProcessingResult.LOST_CLAIM

    logger.info(
        "Notification sent: id=%s attempt=%s",
        notification_id,
        notification.attempts,
    )

    return NotificationProcessingResult.SENT
