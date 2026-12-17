from django import forms
from django.utils import timezone
from django.utils.dateparse import parse_datetime

from apps.organization.models import Department

from .services import get_ticket_transfer_revision


class TicketTransferForm(forms.Form):
    """
    Форма переадресации заявки в другой отдел.

    Скрытые поля используются для проверки
    актуальности состояния заявки.
    """

    new_department = forms.ModelChoiceField(
        label="Новый отдел",
        queryset=Department.objects.none(),
        required=True,
        empty_label="Выберите отдел",
        widget=forms.Select(
            attrs={
                "class": "form-select",
            },
        ),
        error_messages={
            "required": (
                "Необходимо выбрать новый отдел."
            ),
            "invalid_choice": (
                "Выбранный отдел недоступен "
                "для переадресации."
            ),
        },
    )

    reason = forms.CharField(
        label="Причина переадресации",
        required=True,
        max_length=2000,
        strip=True,
        widget=forms.Textarea(
            attrs={
                "class": "form-control",
                "rows": 3,
                "placeholder": (
                    "Укажите причину передачи "
                    "заявки в другой отдел"
                ),
            },
        ),
        error_messages={
            "required": (
                "Необходимо указать причину "
                "переадресации."
            ),
            "max_length": (
                "Причина переадресации не может "
                "превышать 2000 символов."
            ),
        },
    )

    expected_department_id = forms.IntegerField(
        required=True,
        min_value=1,
        widget=forms.HiddenInput(),
    )

    expected_updated_at = forms.CharField(
        required=True,
        max_length=40,
        widget=forms.HiddenInput(),
    )

    expected_transfer_revision = forms.IntegerField(
        required=True,
        min_value=0,
        widget=forms.HiddenInput(),
    )

    def __init__(
        self,
        *args,
        ticket,
        **kwargs,
    ):
        super().__init__(*args, **kwargs)

        self.ticket = ticket

        # Только активные отделы, за исключением
        # текущего отдела заявки.
        self.fields["new_department"].queryset = (
            Department.objects
            .filter(is_active=True)
            .exclude(pk=ticket.department_id)
            .order_by("name")
        )

        # Начальные значения устанавливаем только
        # для новой, незаполненной формы.
        if not self.is_bound:
            self.initial.update({
                "expected_department_id": (
                    ticket.department_id
                ),

                "expected_updated_at": (
                    ticket.updated_at.isoformat(
                        timespec="microseconds",
                    )
                ),

                "expected_transfer_revision": (
                    get_ticket_transfer_revision(
                        ticket.pk,
                    )
                ),
            })

    def clean_expected_updated_at(self):
        """
        Преобразует ISO-строку в datetime
        с сохранением микросекунд
        и информации о часовом поясе.
        """

        raw_value = self.cleaned_data[
            "expected_updated_at"
        ]

        try:
            value = parse_datetime(raw_value)

        except (ValueError, OverflowError):
            value = None

        if (
            value is None
            or timezone.is_naive(value)
        ):
            raise forms.ValidationError(
                "Некорректная версия заявки. "
                "Обновите страницу."
            )

        return value
