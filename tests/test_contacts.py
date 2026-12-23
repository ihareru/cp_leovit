import json

import pytest
from django.urls import reverse


@pytest.fixture
def directory_file(settings, tmp_path):
    settings.PRIVATE_UPLOAD_ROOT = tmp_path
    path = tmp_path / "contacts" / "phonebook.json"
    path.parent.mkdir()
    return path


@pytest.fixture
def employee_client(client, django_user_model):
    employee = django_user_model.objects.create_user(username="contact-reader")
    client.force_login(employee)
    return client


def write_directory(path):
    data = {
        "address": "Тестовый адрес",
        "sections": [
            {
                "title": "ТЕСТОВЫЙ ОТДЕЛ",
                "major": True,
                "rows": [["007", "Специалист", "", "001", "Тестовый сотрудник", "+7 000 000-00-00"]],
            },
            {
                "title": "Подразделение",
                "major": False,
                "rows": [["", "<script>alert(1)</script>", "", "", "", ""]],
            },
        ],
    }
    path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")


def test_contacts_anonymous_redirected(client, directory_file):
    write_directory(directory_file)
    response = client.get(reverse("contacts"))

    assert response.status_code == 302
    assert reverse("login") in response.url
    assert "Тестовый сотрудник" not in response.content.decode()


@pytest.mark.django_db
def test_contacts_authenticated_employee_sees_table(employee_client, directory_file):
    write_directory(directory_file)
    response = employee_client.get(reverse("contacts"))
    content = response.content.decode()

    assert response.status_code == 200
    assert "contacts/phonebook.html" in [template.name for template in response.templates]
    for value in (
        "Тестовый адрес", "ТЕСТОВЫЙ ОТДЕЛ", "Подразделение", "Тестовый сотрудник",
        "007", "001", "+7 000 000-00-00", "Мобильный телефон корпоративный",
    ):
        assert value in content
    assert 'colspan="6"' in content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert "<script>alert(1)</script>" not in content
    assert "no-store" in response["Cache-Control"]
    assert "private" in response["Cache-Control"]


@pytest.mark.django_db
def test_contacts_missing_directory(employee_client, directory_file):
    response = employee_client.get(reverse("contacts"))

    assert response.status_code == 200
    assert "Телефонный справочник пока не загружен." in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("invalid_content", ["{", '[]', '{"address":"","sections":[{"title":"Отдел","major":true,"rows":[["123"]]}]}'])
def test_contacts_invalid_directory(employee_client, directory_file, invalid_content):
    directory_file.write_text(invalid_content, encoding="utf-8")
    response = employee_client.get(reverse("contacts"))

    assert response.status_code == 200
    assert "Не удалось загрузить телефонный справочник." in response.content.decode()


@pytest.mark.django_db
def test_contacts_read_only(employee_client, directory_file):
    write_directory(directory_file)
    original = directory_file.read_bytes()
    response = employee_client.post(reverse("contacts"), {"name": "Изменение"})

    assert response.status_code == 405
    assert directory_file.read_bytes() == original
