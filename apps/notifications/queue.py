import uuid

from dataclasses import dataclass
from datetime import timedelta

from django.conf import settings
from django.db import transaction
from django.db.models import F
from django.utils import timezone

from .models import EmailNotification


@transaction.atomic
def claim_next_notification():
    """
    Захватывает следующее готовое к отправке уведомление.

    Возвращает EmailNotification или None,
    если готовых уведомлений нет.

    Блокировка записи действует только до завершения
    транзакции захвата.
    """
    now = timezone.now()

    notification = (
        EmailNotification.objects
        .select_for_update(skip_locked=True)
        .filter(
            status__in=[
                EmailNotification.Status.PENDING,
                EmailNotification.Status.RETRY,
            ],
            next_attempt_at__lte=now,
            attempts__lt=F("max_attempts"),
        )
        .order_by(
            "next_attempt_at",
            "pk",
        )
        .first()
    )

    if notification is None:
        return None

    notification.status = (
        EmailNotification.Status.PROCESSING
    )

    notification.attempts += 1
    notification.processing_started_at = now
    notification.processing_token = uuid.uuid4()
    notification.next_attempt_at = None

    notification.save(
        update_fields=[
            "status",
            "attempts",
            "processing_started_at",
            "processing_token",
            "next_attempt_at",
            "updated_at",
        ]
    )

    return notification



def mark_notification_sent(
    *,
    notification_id,
    processing_token,
):
    """
    Переводит уведомление в статус SENT.

    Изменение выполняется только в том случае,
    если уведомление принадлежит текущей попытке
    обработки.

    Возвращает True при успешном изменении записи.
    """
    if processing_token is None:
        return False

    now = timezone.now()

    updated = EmailNotification.objects.filter(
        pk=notification_id,
        status=EmailNotification.Status.PROCESSING,
        processing_token=processing_token,
    ).update(
        status=EmailNotification.Status.SENT,
        sent_at=now,
        processing_started_at=None,
        processing_token=None,
        next_attempt_at=None,
        last_error="",
        updated_at=now,
    )

    return updated == 1



def get_notification_retry_delay(attempts):
    """
    Возвращает задержку до следующей попытки
    отправки в секундах.

    attempts — количество уже выполненных
    попыток обработки.
    """
    if attempts < 1:
        raise ValueError(
            "Количество попыток должно быть "
            "не меньше единицы."
        )

    delays = settings.EMAIL_NOTIFICATION_RETRY_DELAYS

    if not delays:
        raise ValueError(
            "Не настроены интервалы "
            "повторных попыток."
        )

    if any(
        type(delay) is not int or delay <= 0
        for delay in delays
    ):
        raise ValueError(
            "Интервалы повторных попыток "
            "должны быть положительными "
            "целыми числами."
        )

    index = min(
        attempts - 1,
        len(delays) - 1,
    )

    return delays[index]



@transaction.atomic
def mark_notification_failed(
    *,
    notification_id,
    processing_token,
    error,
):
    """
    Регистрирует ошибку отправки уведомления.

    Если остались доступные попытки,
    переводит уведомление в RETRY.

    Если лимит попыток исчерпан,
    переводит уведомление в FAILED.

    Возвращает новый статус уведомления
    или None, если запись больше не принадлежит
    текущему обработчику.
    """
    if processing_token is None:
        return None

    notification = (
        EmailNotification.objects
        .select_for_update()
        .filter(
            pk=notification_id,
            status=EmailNotification.Status.PROCESSING,
            processing_token=processing_token,
        )
        .first()
    )

    if notification is None:
        return None

    now = timezone.now()

    error = (
        str(error or "").strip()
        or "Неизвестная ошибка отправки."
    )

    notification.last_error = error[:1000]

    notification.processing_token = None
    notification.processing_started_at = None
    notification.sent_at = None

    if (
        notification.attempts
        >= notification.max_attempts
    ):
        notification.status = (
            EmailNotification.Status.FAILED
        )

        notification.next_attempt_at = None

    else:
        delay = get_notification_retry_delay(
            notification.attempts
        )

        notification.status = (
            EmailNotification.Status.RETRY
        )

        notification.next_attempt_at = (
            now + timedelta(seconds=delay)
        )

    notification.save(
        update_fields=[
            "status",
            "last_error",
            "processing_token",
            "processing_started_at",
            "sent_at",
            "next_attempt_at",
            "updated_at",
        ]
    )

    return notification.status



@dataclass(frozen=True)
class NotificationRecoveryResult:
    """
    Результат восстановления зависших уведомлений.
    """

    recovered: int = 0
    retry: int = 0
    failed: int = 0



@transaction.atomic
def recover_stale_notifications(*, limit=100):
    """
    Восстанавливает уведомления, зависшие
    в статусе PROCESSING.

    Обрабатывает не более limit записей
    за один вызов.

    Заблокированные другими обработчиками
    записи пропускаются.

    Возвращает статистику восстановления.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError(
            "Лимит восстановления должен быть "
            "положительным целым числом."
        )

    timeout = (
        settings.EMAIL_NOTIFICATION_PROCESSING_TIMEOUT
    )

    if type(timeout) is not int or timeout < 1:
        raise ValueError(
            "Таймаут обработки уведомлений должен "
            "быть положительным целым числом."
        )

    now = timezone.now()

    cutoff = now - timedelta(
        seconds=timeout,
    )

    notifications = list(
        EmailNotification.objects
        .select_for_update(skip_locked=True)
        .filter(
            status=EmailNotification.Status.PROCESSING,
            processing_started_at__lte=cutoff,
        )
        .order_by(
            "processing_started_at",
            "pk",
        )[:limit]
    )

    retry_count = 0
    failed_count = 0

    error = (
        "Превышено время обработки уведомления "
        f"({timeout} сек.). "
        "Результат предыдущей отправки неизвестен."
    )

    for notification in notifications:
        new_status = mark_notification_failed(
            notification_id=notification.pk,
            processing_token=(
                notification.processing_token
            ),
            error=error,
        )

        if new_status == EmailNotification.Status.RETRY:
            retry_count += 1

        elif new_status == EmailNotification.Status.FAILED:
            failed_count += 1

    return NotificationRecoveryResult(
        recovered=retry_count + failed_count,
        retry=retry_count,
        failed=failed_count,
    )
