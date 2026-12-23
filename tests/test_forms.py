import pytest

from django.contrib.auth.models import Permission
from django.urls import reverse
from pytest_django.asserts import (
    assertContains,
    assertNotContains,
    assertTemplateUsed,
)


@pytest.fixture
def employee(django_user_model):
    return django_user_model.objects.create_user(
        username="forms_employee",
        password="TestPassword123!",
    )


@pytest.mark.django_db
def test_forms_landing_page_with_permission(client, employee):
    permission = Permission.objects.get(
        content_type__app_label="forms",
        codename="access_forms",
    )
    employee.user_permissions.add(permission)
    client.force_login(employee)

    response = client.get(reverse("forms"))

    assertTemplateUsed(response, "forms/index.html")
    assertContains(
        response,
        '<a class="btn btn-success mt-3" '
        'href="https://forms.leovit.ru/" '
        'target="_blank" rel="noopener noreferrer">'
        'Перейти в сервис «ЛЕОВИТ Формы»</a>',
        html=True,
    )


@pytest.mark.django_db
def test_forms_link_hidden_without_permission(client, employee):
    client.force_login(employee)

    response = client.get(reverse("forms"))

    assertNotContains(
        response,
        'href="https://forms.leovit.ru/"',
        status_code=403,
    )
