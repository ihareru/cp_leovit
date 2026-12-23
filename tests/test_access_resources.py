import re

import pytest
from django.conf import settings
from django.urls import reverse

from apps.access.resources import DEMO_RESOURCES, get_demo_resources


def test_resource_labels_and_urls():
    assert get_demo_resources() == [
        {"name": "common", "url": "leovit-resource://open/common"},
        {"name": "exchange", "url": "leovit-resource://open/exchange"},
        {"name": "Латвия", "url": "leovit-resource://open/latvia"},
    ]


def test_windows_launcher_maps_the_same_demo_resources():
    # Keep both ends of the demo protocol synchronized.
    source = (
        settings.BASE_DIR
        / "deploy"
        / "windows"
        / "resource-launcher"
        / "ResourceLauncher.cs"
    ).read_text(encoding="utf-8-sig")

    launcher_resources = re.findall(
        r'case "leovit-resource://open/([^"]+)":\s*return @"([^"]+)";',
        source,
    )

    assert launcher_resources == list(DEMO_RESOURCES)


@pytest.mark.django_db
def test_resources_require_login(client):
    response = client.get(reverse("access"))

    assert response.status_code == 302
    assert reverse("login") in response.url


@pytest.mark.django_db
def test_resources_render_for_authenticated_employee(client, django_user_model):
    user = django_user_model.objects.create_user(
        username="ivanov",
        first_name="Иван",
        last_name="Иванов",
        password="TestPassword123!",
    )
    client.force_login(user)

    response = client.get(reverse("access"))

    assert response.status_code == 200
    assert reverse("access") == "/access/"
    assert response.context["resources"] == get_demo_resources()

    content = response.content.decode("utf-8")
    for resource in get_demo_resources():
        assert f'href="{resource["url"]}">{resource["name"]}</a>' in content

    assert 'href="file://' not in content
    assert "\\\\air\\" not in content


@pytest.mark.django_db
def test_query_parameter_cannot_add_resource(client, django_user_model):
    user = django_user_model.objects.create_user(username="employee")
    client.force_login(user)

    response = client.get(
        reverse("access"),
        {"resource": "unknown", "path": r"\\other-server\share"},
    )

    assert response.status_code == 200
    assert response.context["resources"] == get_demo_resources()
    assert "leovit-resource://open/unknown" not in response.content.decode("utf-8")
