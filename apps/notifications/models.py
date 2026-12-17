
from django.conf import settings
from django.core.validators import MinValueValidator
from django.db import models
from django.db.models import F, Q
from django.utils import timezone


def get_default_max_attempts():
    return settings.EMAIL_NOTIFICATION_MAX_ATTEMPTS


class EmailNotification(models.Model):
    """
    Постоянная очередь почтовых уведомлений.

    Уведомления сохраняются в PostgreSQL и
    обрабатываются отдельным фоновым процессом.
    """

    class Event(models.TextChoices):
        TICKET_CREATED = (
            "ticket_created",
            "Создание заявки",
        )

        TICKET_COMPLETED = (
            "ticket_completed",
            "Исполнение заявки",
        )

        TICKET_REJECTED = (
            "ticket_rejected",
            "Отклонение заявки",
        )

        TICKET_TRANSFERRED_AUTHOR = (
            "ticket_transferred_author",
            "Переадресация заявки (автор)",
        )

        TICKET_TRANSFERRED_DEPARTMENT = (
            "ticket_transferred_department",
            "Переадресация заявки (отдел)",
        )

    class Status(models.TextChoices):
        PENDING = (
            "pending",
            "Ожидает отправки",
        )

        PROCESSING = (
            "processing",
            "Отправляется",
        )

        RETRY = (
            "retry",
            "Ожидает повторной попытки",
        )

        SENT = (
            "sent",
            "Отправлено",
        )

        FAILED = (
            "failed",
            "Ошибка отправки",
        )

        SKIPPED = (
            "skipped",
            "Пропущено",
        )

    ticket = models.ForeignKey(
        "tickets.Ticket",
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="email_notifications",
        verbose_name="Заявка",
    )

    ticket_number = models.PositiveBigIntegerField(
        "Номер заявки",
        editable=False,
    )

    event = models.CharField(
        "Тип события",
        max_length=30,
        choices=Event.choices,
    )

    recipient = models.EmailField(
        "Получатель",
        max_length=254,
        blank=True,
    )

    subject = models.CharField(
        "Тема письма",
        max_length=255,
    )

    body = models.TextField(
        "Текст письма",
    )

    status = models.CharField(
        "Статус",
        max_length=20,
        choices=Status.choices,
        default=Status.PENDING,
    )

    attempts = models.PositiveIntegerField(
        "Количество попыток",
        default=0,
    )

    max_attempts = models.PositiveIntegerField(
        "Максимальное количество попыток",
        default=get_default_max_attempts,
        validators=[
            MinValueValidator(1),
        ],
    )

    next_attempt_at = models.DateTimeField(
        "Следующая попытка",
        default=timezone.now,
        null=True,
        blank=True,
    )

    processing_started_at = models.DateTimeField(
        "Начало обработки",
        null=True,
        blank=True,
    )

    processing_token = models.UUIDField(
        "Идентификатор обработки",
        null=True,
        blank=True,
        editable=False,
    )

    last_error = models.TextField(
        "Последняя ошибка",
        blank=True,
        default="",
    )

    deduplication_key = models.CharField(
        "Ключ уникальности уведомления",
        max_length=150,
        unique=True,
        editable=False,
    )

    created_at = models.DateTimeField(
        "Дата создания",
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        "Дата изменения",
        auto_now=True,
    )

    sent_at = models.DateTimeField(
        "Дата отправки",
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = "Почтовое уведомление"
        verbose_name_plural = "Почтовые уведомления"

        ordering = [
            "-created_at",
            "-pk",
        ]

        indexes = [
            models.Index(
                fields=[
                    "next_attempt_at",
                    "id",
                ],
                condition=Q(
                    status__in=[
                        "pending",
                        "retry",
                    ],
                ),
                name="notif_ready_queue_idx",
            ),

            models.Index(
                fields=[
                    "processing_started_at",
                    "id",
                ],
                condition=Q(
                    status="processing",
                ),
                name="notif_processing_idx",
            ),

            models.Index(
                fields=[
                    "status",
                    "-created_at",
                ],
                name="notif_status_created_idx",
            ),
        ]

        constraints = [
            models.CheckConstraint(
                condition=Q(
                    max_attempts__gte=1,
                ),
                name="notif_max_attempts_positive",
            ),

            models.CheckConstraint(
                condition=Q(
                    attempts__lte=F(
                        "max_attempts"
                    ),
                ),
                name="notif_attempts_within_limit",
            ),

            models.CheckConstraint(
                condition=Q(
                    status__in=[
                        "pending",
                        "processing",
                        "retry",
                        "sent",
                        "failed",
                        "skipped",
                    ],
                ),
                name="notif_valid_status",
            ),

            models.CheckConstraint(
                condition=Q(
                    event__in=[
                        "ticket_created",
                        "ticket_completed",
                        "ticket_rejected",
                        "ticket_transferred_author",
                        "ticket_transferred_department",
                    ],
                ),
                name="notif_valid_event",
            ),

            models.CheckConstraint(
                condition=(
                    Q(
                        status="skipped",
                    )
                    | ~Q(
                        recipient="",
                    )
                ),
                name="notif_recipient_required",
            ),

            models.CheckConstraint(
                condition=(
                    (
                        Q(status="sent")
                        & Q(sent_at__isnull=False)
                    )
                    | (
                        ~Q(status="sent")
                        & Q(sent_at__isnull=True)
                    )
                ),
                name="notif_sent_at_consistent",
            ),

            models.CheckConstraint(
                condition=(
                    (
                        Q(status="processing")
                        & Q(
                            processing_token__isnull=False
                        )
                        & Q(
                            processing_started_at__isnull=False
                        )
                    )
                    | (
                        ~Q(status="processing")
                        & Q(
                            processing_token__isnull=True
                        )
                        & Q(
                            processing_started_at__isnull=True
                        )
                    )
                ),
                name="notif_processing_consistent",
            ),

            models.CheckConstraint(
                condition=(
                    (
                        Q(
                            status__in=[
                                "pending",
                                "retry",
                            ],
                        )
                        & Q(
                            next_attempt_at__isnull=False
                        )
                    )
                    | (
                        ~Q(
                            status__in=[
                                "pending",
                                "retry",
                            ],
                        )
                        & Q(
                            next_attempt_at__isnull=True
                        )
                    )
                ),
                name="notif_schedule_consistent",
            ),

            models.CheckConstraint(
                condition=(
                    ~Q(
                        status__in=[
                            "pending",
                            "retry",
                        ],
                    )
                    | Q(
                        attempts__lt=F(
                            "max_attempts"
                        ),
                    )
                ),
                name="notif_queue_has_attempts",
            ),

            models.CheckConstraint(
                condition=(
                    ~Q(
                        status="skipped",
                    )
                    | (
                        Q(attempts=0)
                        & ~Q(last_error="")
                    )
                ),
                name="notif_skipped_consistent",
            ),

            models.CheckConstraint(
                condition=(
                    ~Q(
                        deduplication_key="",
                    )
                ),
                name="notif_dedup_key_required",
            ),

            models.CheckConstraint(
                condition=Q(
                    ticket_number__gt=0,
                ),
                name="notif_ticket_number_positive",
            ),
        ]

    def __str__(self):
        return (
            f"Заявка №{self.ticket_number} — "
            f"{self.get_event_display()} — "
            f"{self.get_status_display()}"
        )

    @property
    def is_terminal(self):
        return self.status in (
            self.Status.SENT,
            self.Status.FAILED,
            self.Status.SKIPPED,
        )

    @property
    def remaining_attempts(self):
        return max(
            0,
            self.max_attempts - self.attempts,
        )
