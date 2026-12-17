import uuid

from django.conf import settings
from django.core.exceptions import ValidationError
from django.db import models, transaction
from django.utils import timezone

from apps.organization.models import Department

from django.db import models

from .attachment_storage import private_ticket_storage


class TicketAccess(models.Model):
    """
    Служебная модель для глобальных разрешений
    сервиса заявок.
    """

    class Meta:
        managed = False
        default_permissions = ()
        permissions = [
            (
                "view_all_tickets",
                "Может просматривать все заявки",
            ),
        ]
        verbose_name = "Право доступа к заявкам"
        verbose_name_plural = "Права доступа к заявкам"


class TicketCounter(models.Model):
    """
    Счётчик номеров заявок.

    Используется для безопасной нумерации
    при одновременном создании заявок.
    """

    name = models.CharField(
        max_length=30,
        primary_key=True,
    )

    last_number = models.PositiveBigIntegerField(
        default=0,
    )

    class Meta:
        verbose_name = "Счётчик заявок"
        verbose_name_plural = "Счётчики заявок"

    def __str__(self):
        return f"{self.name}: {self.last_number}"


class Ticket(models.Model):

    class Status(models.TextChoices):
        CREATED = "created", "Создана"
        IN_PROGRESS = "in_progress", "В работе"
        COMPLETED = "completed", "Исполнена"
        REJECTED = "rejected", "Отклонена"

    number = models.PositiveBigIntegerField(
        "Номер заявки",
        unique=True,
        editable=False,
    )

    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="created_tickets",
        verbose_name="Автор",
    )

    department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="tickets",
        verbose_name="Отдел",
    )

    title = models.CharField(
        "Название заявки",
        max_length=255,
    )

    description = models.TextField(
        "Описание",
    )

    assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="assigned_tickets",
        verbose_name="Исполнитель",
    )

    status = models.CharField(
        "Статус",
        max_length=20,
        choices=Status.choices,
        default=Status.CREATED,
    )

    requested_due_date = models.DateField(
        "Желаемый срок выполнения",
        null=True,
        blank=True,
    )

    due_date = models.DateField(
        "Текущий срок выполнения",
        null=True,
        blank=True,
    )

    created_at = models.DateTimeField(
        "Дата создания",
        auto_now_add=True,
    )

    updated_at = models.DateTimeField(
        "Дата изменения",
        auto_now=True,
    )

    assigned_at = models.DateTimeField(
        "Дата назначения",
        null=True,
        blank=True,
    )

    completed_at = models.DateTimeField(
        "Дата исполнения",
        null=True,
        blank=True,
    )

    class Meta:
        verbose_name = "Заявка"
        verbose_name_plural = "Заявки"
        ordering = ["-created_at", "-number"]

    def __str__(self):
        return f"№{self.number} — {self.title}"

    def clean(self):
        super().clean()

        if self.department_id and not self.department.is_active:
            raise ValidationError({
                "department": "Нельзя создать заявку в неактивный отдел."
            })

    @classmethod
    def next_number(cls):
        """
        Получение следующего номера заявки.

        Счётчик должен быть предварительно создан
        миграцией данных.
        """

        counter = TicketCounter.objects.select_for_update().get(
            name="tickets",
        )

        counter.last_number += 1
        counter.save(update_fields=["last_number"])

        return counter.last_number

    def save(self, *args, **kwargs):
        if self._state.adding:
            with transaction.atomic():
                if self.number is None:
                    self.number = self.next_number()

                if self.due_date is None:
                    self.due_date = self.requested_due_date

                return super().save(*args, **kwargs)

        return super().save(*args, **kwargs)


class TicketDueDateHistory(models.Model):

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="due_date_history",
        verbose_name="Заявка",
    )

    old_due_date = models.DateField(
        "Предыдущий срок",
        null=True,
        blank=True,
    )

    new_due_date = models.DateField(
        "Новый срок",
        null=True,
        blank=True,
    )

    changed_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ticket_due_date_changes",
        verbose_name="Кто изменил",
    )

    reason = models.TextField(
        "Причина изменения",
        blank=True,
    )

    changed_at = models.DateTimeField(
        "Дата изменения",
        auto_now_add=True,
    )

    class Meta:
        verbose_name = "История срока заявки"
        verbose_name_plural = "История сроков заявок"
        ordering = ["-changed_at"]

    def __str__(self):
        return f"Заявка №{self.ticket.number}: {self.old_due_date} → {self.new_due_date}"


class TicketActionHistory(models.Model):

    class Action(models.TextChoices):
        TAKEN = "taken", "Взята в работу"
        ASSIGNED = "assigned", "Назначен исполнитель"
        REASSIGNED = "reassigned", "Исполнитель изменён"
        COMPLETED = "completed", "Исполнена"
        REJECTED = "rejected", "Отклонена"

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="action_history",
        verbose_name="Заявка",
    )

    action = models.CharField(
        "Действие",
        max_length=20,
        choices=Action.choices,
    )

    actor = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ticket_actions",
        verbose_name="Кто выполнил",
    )

    old_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    new_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
    )

    comment = models.TextField(
        "Комментарий или причина",
        blank=True,
    )

    created_at = models.DateTimeField(
        "Дата действия",
        default=timezone.now,
        editable=False,
    )

    class Meta:
        verbose_name = "Действие по заявке"
        verbose_name_plural = "История действий по заявкам"
        ordering = ["-created_at", "-pk"]

    def __str__(self):
        return f"№{self.ticket.number}: {self.get_action_display()}"


class TicketComment(models.Model):
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="comments",
        verbose_name="Заявка",
    )

    author = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ticket_comments",
        verbose_name="Автор комментария",
    )

    text = models.TextField(
        "Текст комментария",
        max_length=5000,
    )

    created_at = models.DateTimeField(
        "Дата создания",
        default=timezone.now,
        editable=False,
    )

    class Meta:
        verbose_name = "Комментарий заявки"
        verbose_name_plural = "Комментарии заявок"
        ordering = ["created_at", "pk"]

    def __str__(self):
        return (
            f"Комментарий к заявке №{self.ticket.number} "
            f"от {self.author}"
        )


def ticket_attachment_path(instance, filename):
    extension = filename.rsplit(".", 1)[-1].lower()
    return (
        f"tickets/{instance.ticket_id}/"
        f"{uuid.uuid4().hex}.{extension}"
    )


class TicketAttachment(models.Model):
    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="attachments",
        verbose_name="Заявка",
    )

    comment = models.ForeignKey(
        "TicketComment",
        on_delete=models.CASCADE,
        related_name="attachments",
        null=True,
        blank=True,
        verbose_name="Комментарий",
    )

    uploaded_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ticket_attachments",
        verbose_name="Загрузил",
    )

    file = models.FileField(
        "Файл",
        upload_to=ticket_attachment_path,
        storage=private_ticket_storage,
        max_length=500,
    )

    original_name = models.CharField(
        "Исходное имя",
        max_length=255,
    )

    size = models.PositiveBigIntegerField(
        "Размер в байтах",
    )

    created_at = models.DateTimeField(
        "Дата загрузки",
        default=timezone.now,
        editable=False,
    )

    deleted_at = models.DateTimeField(
        "Дата удаления",
        null=True,
        blank=True,
        editable=False,
    )

    deleted_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="deleted_ticket_attachments",
        verbose_name="Удалил",
    )

    @property
    def is_deleted(self):
        return self.deleted_at is not None

    class Meta:
        verbose_name = "Вложение заявки"
        verbose_name_plural = "Вложения заявок"
        ordering = ["created_at", "pk"]

    def __str__(self):
        return self.original_name


class TicketDepartmentTransferHistory(models.Model):
    """
    История переадресаций заявки между отделами.

    Каждая запись соответствует одной переадресации.
    """

    ticket = models.ForeignKey(
        Ticket,
        on_delete=models.CASCADE,
        related_name="department_transfer_history",
        verbose_name="Заявка",
    )

    old_department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="outgoing_ticket_transfers",
        verbose_name="Предыдущий отдел",
    )

    new_department = models.ForeignKey(
        Department,
        on_delete=models.PROTECT,
        related_name="incoming_ticket_transfers",
        verbose_name="Новый отдел",
    )

    old_assignee = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="Предыдущий исполнитель",
    )

    old_status = models.CharField(
        "Предыдущий статус",
        max_length=20,
        choices=Ticket.Status.choices,
    )

    transferred_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.PROTECT,
        related_name="ticket_department_transfers",
        verbose_name="Кто переадресовал",
    )

    reason = models.TextField(
        "Причина переадресации",
        max_length=2000,
    )

    created_at = models.DateTimeField(
        "Дата переадресации",
        default=timezone.now,
        editable=False,
    )

    class Meta:
        verbose_name = "Переадресация заявки"
        verbose_name_plural = "История переадресаций заявок"

        ordering = [
            "-created_at",
            "-pk",
        ]

        constraints = [
            models.CheckConstraint(
                condition=~models.Q(
                    old_department=models.F(
                        "new_department"
                    ),
                ),
                name="ticket_transfer_different_departments",
                violation_error_message=(
                    "Новый отдел должен отличаться "
                    "от предыдущего."
                ),
            ),

            models.CheckConstraint(
                condition=models.Q(
                    old_status__in=[
                        Ticket.Status.CREATED,
                        Ticket.Status.IN_PROGRESS,
                    ],
                ),
                name="ticket_transfer_valid_old_status",
                violation_error_message=(
                    "Переадресовывать можно только "
                    "созданные заявки и заявки в работе."
                ),
            ),

            models.CheckConstraint(
                condition=models.Q(
                    reason__regex=r"\S",
                ),
                name="ticket_transfer_reason_required",
                violation_error_message=(
                    "Необходимо указать причину "
                    "переадресации."
                ),
            ),
        ]

    def clean(self):
        super().clean()

        self.reason = (self.reason or "").strip()

        if not self.reason:
            raise ValidationError({
                "reason": (
                    "Необходимо указать причину "
                    "переадресации."
                ),
            })

        if len(self.reason) > 2000:
            raise ValidationError({
                "reason": (
                    "Причина переадресации не может "
                    "превышать 2000 символов."
                ),
            })

    def __str__(self):
        return (
            f"Заявка №{self.ticket.number}: "
            f"{self.old_department.name} → "
            f"{self.new_department.name}"
        )
