from datetime import timedelta

import pytest

from django.core.exceptions import ValidationError
from django.db import IntegrityError, transaction
from django.db.models.deletion import ProtectedError
from django.utils import timezone

from apps.notifications.models import EmailNotification
from apps.organization.models import Department
from apps.tickets.models import (
    Ticket,
    TicketDepartmentTransferHistory,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def transfer_data(django_user_model):
    author = django_user_model.objects.create_user(
        username="transfer_author",
        email="transfer_author@example.com",
        password="TestPassword123!",
    )

    manager = django_user_model.objects.create_user(
        username="transfer_manager",
        email="transfer_manager@example.com",
        password="TestPassword123!",
    )

    old_department = Department.objects.create(
        name="ИТ",
        code="transfer_it",
        notification_email="it@example.com",
    )

    new_department = Department.objects.create(
        name="1С",
        code="transfer_1c",
        notification_email="1c@example.com",
    )

    ticket = Ticket.objects.create(
        author=author,
        department=old_department,
        title="Ошибка в программе 1С",
        description="Не проводится документ.",
        requested_due_date=(
            timezone.localdate()
            + timedelta(days=7)
        ),
    )

    return {
        "ticket": ticket,
        "old_department": old_department,
        "new_department": new_department,
        "old_status": Ticket.Status.CREATED,
        "transferred_by": manager,
        "reason": (
            "Вопрос относится к работе в 1С."
        ),
    }


def test_create_transfer_history(transfer_data):
    history = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    assert history.pk is not None
    assert history.ticket == transfer_data["ticket"]

    assert (
        history.old_department
        == transfer_data["old_department"]
    )

    assert (
        history.new_department
        == transfer_data["new_department"]
    )

    assert (
        history.transferred_by
        == transfer_data["transferred_by"]
    )

    assert history.old_status == Ticket.Status.CREATED
    assert history.old_assignee is None
    assert history.reason == transfer_data["reason"]
    assert history.created_at is not None


def test_history_preserves_previous_assignee(
    transfer_data,
    django_user_model,
):
    executor = django_user_model.objects.create_user(
        username="transfer_executor",
        email="transfer_executor@example.com",
    )

    transfer_data["old_assignee"] = executor

    transfer_data["old_status"] = (
        Ticket.Status.IN_PROGRESS
    )

    history = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    history.refresh_from_db()

    assert history.old_assignee == executor

    assert (
        history.old_status
        == Ticket.Status.IN_PROGRESS
    )


def test_ticket_reverse_relation(transfer_data):
    history = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    ticket = transfer_data["ticket"]

    assert (
        ticket.department_transfer_history.get()
        == history
    )


def test_multiple_transfers_are_allowed(transfer_data):
    first = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    second_data = {
        **transfer_data,
        "old_department": first.new_department,
        "new_department": first.old_department,
        "reason": "Возврат заявки в отдел ИТ.",
    }

    second = (
        TicketDepartmentTransferHistory.objects.create(
            **second_data,
        )
    )

    third = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    assert first.pk != second.pk
    assert second.pk != third.pk
    assert first.pk != third.pk

    assert (
        transfer_data["ticket"]
        .department_transfer_history.count()
        == 3
    )


def test_history_ordered_newest_first(transfer_data):
    first = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
            created_at=(
                timezone.now()
                - timedelta(minutes=5)
            ),
        )
    )

    second = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    history_ids = list(
        transfer_data["ticket"]
        .department_transfer_history
        .values_list("pk", flat=True)
    )

    assert history_ids == [
        second.pk,
        first.pk,
    ]


def test_reason_is_normalized(transfer_data):
    transfer_data["reason"] = (
        "  Вопрос относится к 1С.  "
    )

    history = TicketDepartmentTransferHistory(
        **transfer_data,
    )

    history.full_clean()
    history.save()

    assert history.reason == (
        "Вопрос относится к 1С."
    )


@pytest.mark.parametrize(
    "reason",
    [
        "",
        "   ",
        "\t\n",
    ],
)
def test_empty_reason_fails_model_validation(
    transfer_data,
    reason,
):
    transfer_data["reason"] = reason

    history = TicketDepartmentTransferHistory(
        **transfer_data,
    )

    with pytest.raises(ValidationError):
        history.full_clean()


@pytest.mark.parametrize(
    "reason",
    [
        "",
        "   ",
        "\t\n",
    ],
)
def test_empty_reason_rejected_by_database(
    transfer_data,
    reason,
):
    transfer_data["reason"] = reason

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            TicketDepartmentTransferHistory.objects.create(
                **transfer_data,
            )


def test_same_department_rejected_by_database(
    transfer_data,
):
    transfer_data["new_department"] = (
        transfer_data["old_department"]
    )

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            TicketDepartmentTransferHistory.objects.create(
                **transfer_data,
            )


@pytest.mark.parametrize(
    "status",
    [
        Ticket.Status.COMPLETED,
        Ticket.Status.REJECTED,
        "invalid_status",
    ],
)
def test_invalid_old_status_rejected_by_database(
    transfer_data,
    status,
):
    transfer_data["old_status"] = status

    with pytest.raises(IntegrityError):
        with transaction.atomic():
            TicketDepartmentTransferHistory.objects.create(
                **transfer_data,
            )


def test_reason_length_validation(transfer_data):
    transfer_data["reason"] = "А" * 2001

    history = TicketDepartmentTransferHistory(
        **transfer_data,
    )

    with pytest.raises(ValidationError):
        history.full_clean()


def test_history_protects_new_department(
    transfer_data,
):
    TicketDepartmentTransferHistory.objects.create(
        **transfer_data,
    )

    with pytest.raises(ProtectedError):
        transfer_data["new_department"].delete()


def test_history_protects_transferred_by(
    transfer_data,
):
    TicketDepartmentTransferHistory.objects.create(
        **transfer_data,
    )

    with pytest.raises(ProtectedError):
        transfer_data["transferred_by"].delete()


def test_history_protects_old_assignee(
    transfer_data,
    django_user_model,
):
    executor = django_user_model.objects.create_user(
        username="protected_executor",
        email="protected_executor@example.com",
    )

    transfer_data["old_assignee"] = executor

    transfer_data["old_status"] = (
        Ticket.Status.IN_PROGRESS
    )

    TicketDepartmentTransferHistory.objects.create(
        **transfer_data,
    )

    with pytest.raises(ProtectedError):
        executor.delete()


def test_history_string_representation(
    transfer_data,
):
    history = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    ticket = transfer_data["ticket"]

    assert str(history) == (
        f"Заявка №{ticket.number}: ИТ → 1С"
    )


def test_creating_history_does_not_change_ticket(
    transfer_data,
):
    ticket = transfer_data["ticket"]

    old_department_id = ticket.department_id
    old_status = ticket.status
    old_due_date = ticket.due_date
    old_number = ticket.number

    TicketDepartmentTransferHistory.objects.create(
        **transfer_data,
    )

    ticket.refresh_from_db()

    assert ticket.department_id == old_department_id
    assert ticket.status == old_status
    assert ticket.due_date == old_due_date
    assert ticket.number == old_number


def test_creating_history_does_not_send_notification(
    transfer_data,
    mailoutbox,
):
    ticket = transfer_data["ticket"]

    initial_count = EmailNotification.objects.filter(
        ticket=ticket,
    ).count()

    TicketDepartmentTransferHistory.objects.create(
        **transfer_data,
    )

    assert (
        EmailNotification.objects.filter(
            ticket=ticket,
        ).count()
        == initial_count
    )

    assert len(mailoutbox) == 0


def test_history_deleted_with_ticket(transfer_data):
    history = (
        TicketDepartmentTransferHistory.objects.create(
            **transfer_data,
        )
    )

    history_id = history.pk

    transfer_data["ticket"].delete()

    assert not (
        TicketDepartmentTransferHistory.objects.filter(
            pk=history_id,
        ).exists()
    )


def test_history_transaction_rollback(transfer_data):
    with pytest.raises(RuntimeError):
        with transaction.atomic():
            TicketDepartmentTransferHistory.objects.create(
                **transfer_data,
            )

            raise RuntimeError(
                "Принудительный откат транзакции."
            )

    assert not (
        TicketDepartmentTransferHistory.objects.filter(
            ticket=transfer_data["ticket"],
        ).exists()
    )
