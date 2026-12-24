import pytest
from django.urls import reverse


HELPDESK_PAGES = [
    ("helpdesk:index", "/help/", "Справочная"),
    ("helpdesk:new_employee", "/help/new-employee/", "Новый сотрудник"),
    ("helpdesk:faq", "/help/faq/", "Частые вопросы"),
]


@pytest.fixture
def employee_client(client, django_user_model):
    employee = django_user_model.objects.create_user(
        username="helpdesk_employee",
        password="TestPassword123!",
    )
    assert not employee.groups.exists()
    assert not employee.is_staff
    assert not employee.is_superuser
    client.force_login(employee)
    return client


@pytest.mark.django_db
@pytest.mark.parametrize("url_name,path,title", HELPDESK_PAGES)
def test_helpdesk_requires_login(client, url_name, path, title):
    assert reverse(url_name) == path
    response = client.get(path)

    assert response.status_code == 302
    assert response.url == f"{reverse('login')}?next={path}"


@pytest.mark.django_db
@pytest.mark.parametrize("url_name,path,title", HELPDESK_PAGES)
def test_helpdesk_available_without_groups(employee_client, url_name, path, title):
    assert reverse(url_name) == path
    response = employee_client.get(path)

    assert response.status_code == 200
    assert f"<h1>{title}</h1>" in response.content.decode("utf-8")


@pytest.mark.django_db
def test_helpdesk_in_portal_navigation_and_home(employee_client):
    response = employee_client.get(reverse("home"))
    content = response.content.decode("utf-8")

    assert response.status_code == 200
    assert content.count('href="/help/"') == 2  # Меню и карточка сервиса.
    assert "Открыть справочную" in content


@pytest.mark.django_db
def test_helpdesk_hidden_for_anonymous_users(client):
    response = client.get(reverse("login"))

    assert response.status_code == 200
    assert 'href="/help/"' not in response.content.decode("utf-8")


@pytest.mark.django_db
def test_helpdesk_index_links_to_both_subsections(employee_client):
    response = employee_client.get(reverse("helpdesk:index"))
    content = response.content.decode("utf-8")

    assert 'href="/help/new-employee/"' in content
    assert 'href="/help/faq/"' in content
    assert 'href="/help/" aria-current="page"' in content


@pytest.mark.django_db
def test_new_employee_demo_content(employee_client):
    response = employee_client.get(reverse("helpdesk:new_employee"))
    content = response.content.decode("utf-8")

    assert "Демонстрационные материалы" in content
    assert "Первые шаги" in content
    assert "Корпоративная электронная почта" in content
    assert "Куда обратиться за помощью" in content
    assert 'href="/tickets/create/"' in content
    assert 'href="/help/"' in content


@pytest.mark.django_db
def test_faq_contains_five_expandable_questions(employee_client):
    response = employee_client.get(reverse("helpdesk:faq"))
    content = response.content.decode("utf-8")

    assert "Демонстрационные материалы" in content
    assert content.count("<details ") == 5
    assert content.count("<summary>") == 5
    assert content.count("</details>") == 5
    assert "Microsoft Outlook" in content
    assert "доменной учётной записи" in content
    assert "сетевой папке" in content
    assert "Как создать заявку" in content
    assert "принтер не печатает" in content
    assert "PST-файла" in content
