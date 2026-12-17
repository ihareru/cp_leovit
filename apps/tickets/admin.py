from django.contrib import admin

from .models import (
    Ticket,
    TicketCounter,
    TicketDueDateHistory,
    TicketComment,
    TicketDepartmentTransferHistory,
)


class TicketDueDateHistoryInline(admin.TabularInline):
    model = TicketDueDateHistory
    extra = 0
    can_delete = False

    readonly_fields = [
        "old_due_date",
        "new_due_date",
        "changed_by",
        "reason",
        "changed_at",
    ]

    def has_add_permission(self, request, obj=None):
        return False


class TicketDepartmentTransferHistoryInline(
    admin.TabularInline
):
    model = TicketDepartmentTransferHistory

    extra = 0
    can_delete = False

    readonly_fields = [
        "old_department",
        "new_department",
        "old_status",
        "old_assignee",
        "transferred_by",
        "reason",
        "created_at",
    ]

    fields = readonly_fields

    def has_view_permission(
        self,
        request,
        obj=None,
    ):
        return (
            request.user.is_active
            and request.user.is_superuser
        )

    def has_add_permission(
        self,
        request,
        obj=None,
    ):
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


@admin.register(Ticket)
class TicketAdmin(admin.ModelAdmin):

    list_display = [
        "number",
        "title",
        "department",
        "author",
        "assignee",
        "status",
        "due_date",
        "created_at",
    ]

    list_filter = [
        "status",
        "department",
        "created_at",
    ]

    search_fields = [
        "title",
        "description",
        "author__username",
        "assignee__username",
    ]

    autocomplete_fields = [
        "author",
        "department",
        "assignee",
    ]

    readonly_fields = [
        "number",
        "created_at",
        "updated_at",
        "assigned_at",
        "completed_at",
    ]

    inlines = [
        TicketDueDateHistoryInline,
        TicketDepartmentTransferHistoryInline,
    ]

    def get_readonly_fields(self, request, obj=None):
        fields = list(
            super().get_readonly_fields(request, obj)
        )

        if obj is not None:
            fields.extend([
                "department",
                "status",
                "assignee",
                "requested_due_date",
                "due_date",
            ])

        return fields

    def save_model(
            self,
            request,
            obj,
            form,
            change,
    ):
        # Создание новой заявки оставляем
        # без изменений.
        if not change:
            super().save_model(
                request,
                obj,
                form,
                change,
            )
            return

        # При редактировании сохраняем только
        # разрешённые и фактически изменённые поля.
        editable_fields = (
            "author",
            "title",
            "description",
        )

        changed_fields = [
            field
            for field in editable_fields
            if field in form.changed_data
        ]

        if not changed_fields:
            return

        obj.save(
            update_fields=[
                *changed_fields,
                "updated_at",
            ],
        )


@admin.register(TicketCounter)
class TicketCounterAdmin(admin.ModelAdmin):
    list_display = ["name", "last_number"]
    readonly_fields = ["name", "last_number"]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TicketDueDateHistory)
class TicketDueDateHistoryAdmin(admin.ModelAdmin):
    list_display = [
        "ticket",
        "old_due_date",
        "new_due_date",
        "changed_by",
        "changed_at",
    ]

    readonly_fields = [
        "ticket",
        "old_due_date",
        "new_due_date",
        "changed_by",
        "reason",
        "changed_at",
    ]

    def has_add_permission(self, request):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TicketComment)
class TicketCommentAdmin(admin.ModelAdmin):
    list_display = [
        "ticket",
        "author",
        "created_at",
    ]

    search_fields = [
        "ticket__number",
        "author__username",
        "text",
    ]

    list_filter = [
        "created_at",
    ]

    readonly_fields = [
        "ticket",
        "author",
        "text",
        "created_at",
    ]

    def has_add_permission(self, request):
        return False

    def has_change_permission(self, request, obj=None):
        return False

    def has_delete_permission(self, request, obj=None):
        return False


@admin.register(TicketDepartmentTransferHistory)
class TicketDepartmentTransferHistoryAdmin(
    admin.ModelAdmin
):

    list_display = [
        "ticket",
        "old_department",
        "new_department",
        "old_status",
        "old_assignee",
        "transferred_by",
        "created_at",
    ]

    list_filter = [
        "old_department",
        "new_department",
        "old_status",
        "created_at",
    ]

    search_fields = [
        "=ticket__number",
        "ticket__title",
        "old_department__name",
        "new_department__name",
        "transferred_by__username",
        "reason",
    ]

    ordering = [
        "-created_at",
        "-pk",
    ]

    list_select_related = [
        "ticket",
        "old_department",
        "new_department",
        "old_assignee",
        "transferred_by",
    ]

    date_hierarchy = "created_at"

    list_per_page = 50

    actions = None

    readonly_fields = [
        "id",
        "ticket",
        "old_department",
        "new_department",
        "old_assignee",
        "old_status",
        "transferred_by",
        "reason",
        "created_at",
    ]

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
