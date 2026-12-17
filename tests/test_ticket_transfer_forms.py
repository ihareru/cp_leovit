from datetime import datetime, timedelta

import pytest

from django.core.exceptions import ValidationError
from django.utils import timezone

from apps.organization.models import (
    Department,
    DepartmentMembership,
)

from apps.tickets.models import Ticket

from apps.tickets.services import transfer_ticket

from apps.tickets.transfer_forms import (
    TicketTransferForm,
)


pytestmark = pytest.mark.django_db


@pytest.fixture
def form_data(django_user_model):
    author = django_user_model.objects.create_user(
        username="transfer_form_author",
        email="transfer_form_author@example.com",
    )

    manager = django_user_model.objects.create_user(
        username="transfer_form_manager",
        email="transfer_form_manager@example.com",
    )

    current_department = Department.objects.create(
        name="ИТ",
        code="transfer_form_it",
        notification_email="it@example.com",
    )

    target_department = Department.objects.create(
        name="1С",
        code="transfer_form_1c",
        notification_email="1c@example.com",
    )

    other_department = Department.objects.create(
        name="Эксплуатация",
        code="transfer_form_operations",
    )

    inactive_department = Department.objects.create(
        name="Архивный отдел",
        code="transfer_form_inactive",
        is_active=False,
    )

    DepartmentMembership.objects.create(
        user=manager,
        department=current_department,
        role=DepartmentMembership.Role.MANAGER,
    )

    ticket = Ticket.objects.create(
        author=author,
        department=current_department,
        title="Ошибка в программе 1С",
        description="Не проводится документ.",
        requested_due_date=(
            timezone.localdate()
            + timedelta(days=7)
        ),
    )

    return {
        "ticket": ticket,
        "author": author,
        "manager": manager,
        "current_department": current_department,
        "target_department": target_department,
        "other_department": other_department,
        "inactive_department": inactive_department,
    }


def make_post_data(data, **overrides):
    """
    Имитирует данные POST-запроса,
    отправленного из формы переадресации.
    """

    form = TicketTransferForm(
        ticket=data["ticket"],
    )

    return {
        "new_department": (
            data["target_department"].pk
        ),
        "reason": "Вопрос относится к работе в 1С.",
        "expected_department_id": (
            form.initial["expected_department_id"]
        ),
        "expected_updated_at": (
            form.initial["expected_updated_at"]
        ),
        "expected_transfer_revision": (
            form.initial[
                "expected_transfer_revision"
            ]
        ),
        **overrides,
    }


def submit_transfer_form(form, ticket, actor):
    """
    Передаёт проверенные данные формы
    в сервис переадресации.
    """

    cleaned_data = form.cleaned_data

    return transfer_ticket(
        ticket_id=ticket.pk,
        new_department_id=(
            cleaned_data["new_department"].pk
        ),
        actor=actor,
        reason=cleaned_data["reason"],
        expected_department_id=(
            cleaned_data["expected_department_id"]
        ),
        expected_updated_at=(
            cleaned_data["expected_updated_at"]
        ),
        expected_transfer_revision=(
            cleaned_data["expected_transfer_revision"]
        ),
    )


def test_only_available_departments_are_listed(
    form_data,
):
    data = form_data

    form = TicketTransferForm(
        ticket=data["ticket"],
    )

    department_ids = set(
        form.fields["new_department"]
        .queryset
        .values_list("pk", flat=True)
    )

    assert department_ids == {
        data["target_department"].pk,
        data["other_department"].pk,
    }

    assert (
        data["current_department"].pk
        not in department_ids
    )

    assert (
        data["inactive_department"].pk
        not in department_ids
    )


def test_department_without_email_is_available(
    form_data,
):
    data = form_data

    department = data["other_department"]

    assert not department.notification_email

    form = TicketTransferForm(
        ticket=data["ticket"],
    )

    assert (
        form.fields["new_department"]
        .queryset
        .filter(pk=department.pk)
        .exists()
    )


def test_no_available_destination_departments(
    form_data,
):
    data = form_data

    Department.objects.filter(
        pk__in=[
            data["target_department"].pk,
            data["other_department"].pk,
        ],
    ).update(
        is_active=False,
    )

    form = TicketTransferForm(
        ticket=data["ticket"],
    )

    assert not (
        form.fields["new_department"]
        .queryset.exists()
    )


def test_snapshot_fields_are_hidden(
    form_data,
):
    form = TicketTransferForm(
        ticket=form_data["ticket"],
    )

    hidden_fields = {
        field.name
        for field in form.hidden_fields()
    }

    assert hidden_fields == {
        "expected_department_id",
        "expected_updated_at",
        "expected_transfer_revision",
    }

    visible_fields = {
        field.name
        for field in form.visible_fields()
    }

    assert visible_fields == {
        "new_department",
        "reason",
    }


def test_initial_values_preserve_exact_timestamp(
    form_data,
):
    ticket = form_data["ticket"]

    fixed_timestamp = datetime.fromisoformat(
        "2026-12-16T13:45:21.123456+00:00"
    )

    Ticket.objects.filter(
        pk=ticket.pk,
    ).update(
        updated_at=fixed_timestamp,
    )

    ticket.refresh_from_db()

    form = TicketTransferForm(
        ticket=ticket,
    )

    assert (
        form.initial["expected_department_id"]
        == ticket.department_id
    )

    assert (
        form.initial["expected_updated_at"]
        == ticket.updated_at.isoformat(
            timespec="microseconds",
        )
    )

    assert (
        form.initial["expected_transfer_revision"]
        == 0
    )

    rendered_value = (
        form["expected_updated_at"].value()
    )

    assert rendered_value == (
        ticket.updated_at.isoformat(
            timespec="microseconds",
        )
    )

    assert rendered_value in str(
        form["expected_updated_at"],
    )


def test_valid_form_normalizes_reason(
    form_data,
):
    data = form_data

    form = TicketTransferForm(
        make_post_data(
            data,
            reason="  Вопрос относится к 1С.  ",
        ),
        ticket=data["ticket"],
    )

    assert form.is_valid(), form.errors

    assert (
        form.cleaned_data["new_department"]
        == data["target_department"]
    )

    assert (
        form.cleaned_data["reason"]
        == "Вопрос относится к 1С."
    )

    assert (
        form.cleaned_data["expected_updated_at"]
        == data["ticket"].updated_at
    )

    assert (
        form.cleaned_data["expected_department_id"]
        == data["ticket"].department_id
    )

    assert (
        form.cleaned_data["expected_transfer_revision"]
        == 0
    )


@pytest.mark.parametrize(
    "destination",
    [
        "current",
        "inactive",
        "missing",
    ],
)
def test_invalid_destination_is_rejected(
    form_data,
    destination,
):
    data = form_data

    if destination == "current":
        department_id = data["current_department"].pk

    elif destination == "inactive":
        department_id = data["inactive_department"].pk

    else:
        department_id = (
            data["target_department"].pk
            + 1000000
        )

    form = TicketTransferForm(
        make_post_data(
            data,
            new_department=department_id,
        ),
        ticket=data["ticket"],
    )

    assert not form.is_valid()
    assert "new_department" in form.errors


@pytest.mark.parametrize(
    "field",
    [
        "new_department",
        "reason",
        "expected_department_id",
        "expected_updated_at",
        "expected_transfer_revision",
    ],
)
def test_required_fields_cannot_be_omitted(
    form_data,
    field,
):
    data = form_data

    post_data = make_post_data(data)

    post_data.pop(field)

    form = TicketTransferForm(
        post_data,
        ticket=data["ticket"],
    )

    assert not form.is_valid()
    assert field in form.errors


@pytest.mark.parametrize(
    "reason",
    [
        "",
        "  \t\n  ",
    ],
)
def test_empty_reason_is_rejected(
    form_data,
    reason,
):
    data = form_data

    form = TicketTransferForm(
        make_post_data(
            data,
            reason=reason,
        ),
        ticket=data["ticket"],
    )

    assert not form.is_valid()
    assert "reason" in form.errors


def test_reason_exceeding_limit_is_rejected(
    form_data,
):
    data = form_data

    form = TicketTransferForm(
        make_post_data(
            data,
            reason="А" * 2001,
        ),
        ticket=data["ticket"],
    )

    assert not form.is_valid()
    assert "reason" in form.errors


def test_maximum_reason_length_is_allowed(
    form_data,
):
    data = form_data

    reason = "А" * 2000

    form = TicketTransferForm(
        make_post_data(
            data,
            reason=f"  {reason}  ",
        ),
        ticket=data["ticket"],
    )

    assert form.is_valid(), form.errors

    assert form.cleaned_data["reason"] == reason


@pytest.mark.parametrize(
    "field,value",
    [
        (
            "expected_department_id",
            "0",
        ),
        (
            "expected_department_id",
            "invalid",
        ),
        (
            "expected_transfer_revision",
            "-1",
        ),
        (
            "expected_transfer_revision",
            "invalid",
        ),
        (
            "expected_updated_at",
            "invalid",
        ),
        (
            "expected_updated_at",
            "2026-12-16T13:00:00",
        ),
        (
            "expected_updated_at",
            "2026-02-31T13:00:00+00:00",
        ),
    ],
)
def test_invalid_snapshot_fields_are_rejected(
    form_data,
    field,
    value,
):
    data = form_data

    form = TicketTransferForm(
        make_post_data(
            data,
            **{field: value},
        ),
        ticket=data["ticket"],
    )

    assert not form.is_valid()
    assert field in form.errors


def test_stale_snapshot_is_not_overwritten(
    form_data,
):
    data = form_data

    ticket = data["ticket"]

    # Сохраняем исходные данные формы.
    post_data = make_post_data(data)

    old_updated_at = ticket.updated_at

    # Имитируем изменение заявки после
    # открытия пользователем формы.
    Ticket.objects.filter(
        pk=ticket.pk,
    ).update(
        updated_at=(
            old_updated_at
            + timedelta(seconds=1)
        ),
    )

    ticket.refresh_from_db()

    form = TicketTransferForm(
        post_data,
        ticket=ticket,
    )

    # Формат данных корректен.
    assert form.is_valid(), form.errors

    # Старое значение не подменяется актуальным.
    assert (
        form.cleaned_data["expected_updated_at"]
        == old_updated_at
    )

    assert (
        form.cleaned_data["expected_updated_at"]
        != ticket.updated_at
    )

    # Сервис должен отклонить устаревшую форму.
    with pytest.raises(
        ValidationError,
        match="Заявка была изменена",
    ):
        submit_transfer_form(
            form,
            ticket,
            data["manager"],
        )

    assert not (
        ticket.department_transfer_history.exists()
    )


def test_valid_form_can_call_transfer_service(
    form_data,
):
    data = form_data

    ticket = data["ticket"]

    form = TicketTransferForm(
        make_post_data(data),
        ticket=ticket,
    )

    assert form.is_valid(), form.errors

    result = submit_transfer_form(
        form,
        ticket,
        data["manager"],
    )

    result.refresh_from_db()

    assert (
        result.department
        == data["target_department"]
    )

    assert result.status == Ticket.Status.CREATED

    history = (
        result.department_transfer_history.get()
    )

    # После переадресации новая форма должна
    # содержать новую версию истории.
    next_form = TicketTransferForm(
        ticket=result,
    )

    assert (
        next_form.initial[
            "expected_transfer_revision"
        ]
        == history.pk
    )

    assert (
        next_form.initial["expected_department_id"]
        == data["target_department"].pk
    )

    assert (
        next_form.initial["expected_updated_at"]
        == result.updated_at.isoformat(
            timespec="microseconds",
        )
    )

    # Предыдущий отдел снова доступен для выбора.
    assert (
        next_form.fields["new_department"]
        .queryset
        .filter(
            pk=data["current_department"].pk,
        )
        .exists()
    )
