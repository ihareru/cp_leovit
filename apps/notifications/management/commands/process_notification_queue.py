
import logging

from collections import Counter
from datetime import timedelta
from time import monotonic

from django.conf import settings
from django.core.management.base import (
    BaseCommand,
    CommandError,
)
from django.db import DatabaseError, connection
from django.db.models import F, Q
from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.notifications.queue import (
    recover_stale_notifications,
)
from apps.notifications.worker import (
    NotificationProcessingResult,
    process_next_notification,
)


logger = logging.getLogger(__name__)


class Command(BaseCommand):
    help = (
        "Восстанавливает зависшие почтовые уведомления "
        "и обрабатывает очередь отправки."
    )

    def add_arguments(self, parser):
        parser.add_argument(
            "--limit",
            type=int,
            default=100,
            help=(
                "Максимальное количество уведомлений "
                "для обработки за один запуск. "
                "По умолчанию: 100."
            ),
        )

        parser.add_argument(
            "--recovery-limit",
            type=int,
            default=100,
            help=(
                "Максимальное количество зависших "
                "уведомлений для восстановления. "
                "По умолчанию: 100."
            ),
        )

        parser.add_argument(
            "--dry-run",
            action="store_true",
            help=(
                "Показать состояние очереди "
                "без отправки писем "
                "и изменения базы данных."
            ),
        )

    def validate_options(self, options):
        for name in (
            "limit",
            "recovery_limit",
        ):
            value = options[name]

            if type(value) is not int or value < 1:
                raise CommandError(
                    f"Параметр --{name.replace('_', '-')} "
                    "должен быть положительным "
                    "целым числом."
                )

        timeout = (
            settings.EMAIL_NOTIFICATION_PROCESSING_TIMEOUT
        )

        if type(timeout) is not int or timeout < 1:
            raise CommandError(
                "EMAIL_NOTIFICATION_PROCESSING_TIMEOUT "
                "должен быть положительным "
                "целым числом."
            )

        delays = (
            settings.EMAIL_NOTIFICATION_RETRY_DELAYS
        )

        if (
            not isinstance(delays, (list, tuple))
            or not delays
            or any(
                type(delay) is not int or delay < 1
                for delay in delays
            )
        ):
            raise CommandError(
                "EMAIL_NOTIFICATION_RETRY_DELAYS "
                "должен содержать положительные "
                "целые числа."
            )

    def show_queue_status(self, *, limit, recovery_limit):
        """
        Диагностика состояния очереди.

        Не захватывает уведомления,
        не изменяет записи и не отправляет письма.
        """
        now = timezone.now()

        cutoff = now - timedelta(
            seconds=(
                settings
                .EMAIL_NOTIFICATION_PROCESSING_TIMEOUT
            ),
        )

        from django.db.models import Count

        stats = EmailNotification.objects.aggregate(
            total=Count("pk"),

            pending=Count(
                "pk",
                filter=Q(
                    status=EmailNotification.Status.PENDING,
                ),
            ),

            processing=Count(
                "pk",
                filter=Q(
                    status=EmailNotification.Status.PROCESSING,
                ),
            ),

            retry=Count(
                "pk",
                filter=Q(
                    status=EmailNotification.Status.RETRY,
                ),
            ),

            sent=Count(
                "pk",
                filter=Q(
                    status=EmailNotification.Status.SENT,
                ),
            ),

            failed=Count(
                "pk",
                filter=Q(
                    status=EmailNotification.Status.FAILED,
                ),
            ),

            skipped=Count(
                "pk",
                filter=Q(
                    status=EmailNotification.Status.SKIPPED,
                ),
            ),

            ready=Count(
                "pk",
                filter=Q(
                    status__in=[
                        EmailNotification.Status.PENDING,
                        EmailNotification.Status.RETRY,
                    ],
                    next_attempt_at__lte=now,
                    attempts__lt=F("max_attempts"),
                ),
            ),

            stale=Count(
                "pk",
                filter=Q(
                    status=EmailNotification.Status.PROCESSING,
                    processing_started_at__lte=cutoff,
                ),
            ),
        )

        self.stdout.write(
            "DRY-RUN: база данных не изменяется, "
            "письма не отправляются."
        )

        self.stdout.write(
            f"Всего уведомлений: {stats['total']}"
        )

        for status in (
            "pending",
            "processing",
            "retry",
            "sent",
            "failed",
            "skipped",
        ):
            self.stdout.write(
                f"{status.upper()}: {stats[status]}"
            )

        self.stdout.write(
            f"Готово к отправке: {stats['ready']}"
        )

        self.stdout.write(
            f"Зависших уведомлений: {stats['stale']}"
        )

        self.stdout.write(
            f"Лимит обработки: {limit}"
        )

        self.stdout.write(
            f"Лимит восстановления: {recovery_limit}"
        )

    def process_queue(self, *, limit, recovery_limit):
        started_at = monotonic()

        recovery = recover_stale_notifications(
            limit=recovery_limit,
        )

        self.stdout.write(
            "Восстановление: "
            f"recovered={recovery.recovered}, "
            f"retry={recovery.retry}, "
            f"failed={recovery.failed}"
        )

        counters = Counter()

        processed = 0
        queue_empty = False

        for _ in range(limit):
            result = process_next_notification()

            if result == NotificationProcessingResult.EMPTY:
                queue_empty = True
                break

            if result not in (
                NotificationProcessingResult.SENT,
                NotificationProcessingResult.RETRY,
                NotificationProcessingResult.FAILED,
                NotificationProcessingResult.LOST_CLAIM,
            ):
                raise CommandError(
                    "Получен неизвестный результат "
                    "обработки уведомления."
                )

            counters[result] += 1
            processed += 1

        elapsed = monotonic() - started_at

        self.stdout.write(
            f"Обработано уведомлений: {processed}"
        )

        self.stdout.write(
            "SENT: "
            f"{counters[NotificationProcessingResult.SENT]}"
        )

        self.stdout.write(
            "RETRY: "
            f"{counters[NotificationProcessingResult.RETRY]}"
        )

        self.stdout.write(
            "FAILED: "
            f"{counters[NotificationProcessingResult.FAILED]}"
        )

        self.stdout.write(
            "LOST_CLAIM: "
            f"{counters[NotificationProcessingResult.LOST_CLAIM]}"
        )

        if queue_empty:
            self.stdout.write(
                "Нет готовых к отправке уведомлений."
            )
        else:
            self.stdout.write(
                "Достигнут лимит обработки."
            )

        self.stdout.write(
            f"Время выполнения: {elapsed:.2f} сек."
        )

        logger.info(
            "Notification queue processing finished: "
            "processed=%s sent=%s retry=%s failed=%s "
            "lost_claim=%s recovered=%s "
            "recovery_retry=%s recovery_failed=%s "
            "elapsed=%.2f",
            processed,
            counters[NotificationProcessingResult.SENT],
            counters[NotificationProcessingResult.RETRY],
            counters[NotificationProcessingResult.FAILED],
            counters[NotificationProcessingResult.LOST_CLAIM],
            recovery.recovered,
            recovery.retry,
            recovery.failed,
            elapsed,
        )

        if counters[NotificationProcessingResult.LOST_CLAIM]:
            self.stderr.write(
                self.style.WARNING(
                    "Внимание: обнаружена потеря "
                    "токена обработки уведомления."
                )
            )

    def handle(self, *args, **options):
        self.validate_options(options)

        limit = options["limit"]
        recovery_limit = options["recovery_limit"]

        try:
            if options["dry_run"]:
                self.show_queue_status(
                    limit=limit,
                    recovery_limit=recovery_limit,
                )
                return

            if (
                connection.in_atomic_block
                or not connection.get_autocommit()
            ):
                raise CommandError(
                    "Команду обработки очереди нельзя "
                    "запускать внутри транзакции."
                )

            self.process_queue(
                limit=limit,
                recovery_limit=recovery_limit,
            )

        except DatabaseError as exc:
            logger.error(
                "Notification queue database error: "
                "error_type=%s",
                type(exc).__name__,
            )

            raise CommandError(
                "Ошибка базы данных при обработке "
                "очереди уведомлений."
            ) from None
