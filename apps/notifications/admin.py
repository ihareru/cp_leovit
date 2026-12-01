
from django.contrib import admin

from .models import EmailNotification


@admin.register(EmailNotification)
class EmailNotificationAdmin(admin.ModelAdmin):

    list_display = [
        "id",
        "ticket_number",
        "event",
        "recipient",
        "status",
        "attempts_display",
        "created_at",
        "next_attempt_at",
        "sent_at",
    ]

    list_filter = [
        "status",
        "event",
        "created_at",
        "sent_at",
    ]

    search_fields = [
        "=ticket_number",
        "recipient",
        "subject",
        "deduplication_key",
    ]

    ordering = [
        "-created_at",
        "-pk",
    ]

    date_hierarchy = "created_at"

    list_per_page = 50

    list_select_related = (
        "ticket",
    )

    actions = None

    readonly_fields = [
        "id",
        "ticket",
        "ticket_number",
        "event",
        "recipient",
        "subject",
        "body",
        "status",
        "attempts",
        "max_attempts",
        "next_attempt_at",
        "processing_started_at",
        "processing_token",
        "last_error",
        "deduplication_key",
        "created_at",
        "updated_at",
        "sent_at",
    ]

    fieldsets = (
        (
            "Основная информация",
            {
                "fields": (
                    "id",
                    "ticket",
                    "ticket_number",
                    "event",
                    "status",
                ),
            },
        ),
        (
            "Электронное письмо",
            {
                "fields": (
                    "recipient",
                    "subject",
                    "body",
                ),
            },
        ),
        (
            "Состояние отправки",
            {
                "fields": (
                    "attempts",
                    "max_attempts",
                    "next_attempt_at",
                    "sent_at",
                    "last_error",
                ),
            },
        ),
        (
            "Служебная информация",
            {
                "classes": (
                    "collapse",
                ),
                "fields": (
                    "deduplication_key",
                    "processing_started_at",
                    "processing_token",
                    "created_at",
                    "updated_at",
                ),
            },
        ),
    )

    @admin.display(
        description="Попытки",
        ordering="attempts",
    )
    def attempts_display(self, obj):
        return (
            f"{obj.attempts}/"
            f"{obj.max_attempts}"
        )

    def has_module_permission(self, request):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_view_permission(
        self,
        request,
        obj=None,
    ):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_add_permission(self, request):
        return False

    def has_change_permission(
        self,
        request,
        obj=None,
    ):
        return False

    def has_delete_permission(
        self,
        request,
        obj=None,
    ):
        return False
