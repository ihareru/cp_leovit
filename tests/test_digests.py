import hashlib
import json

import pytest
from django.contrib.staticfiles import finders
from django.urls import reverse


@pytest.fixture
def archive_file(settings, tmp_path):
    settings.PRIVATE_UPLOAD_ROOT = tmp_path
    path = tmp_path / "digest" / "digests.json"
    path.parent.mkdir()
    return path


@pytest.fixture
def employee_client(client, django_user_model):
    user = django_user_model.objects.create_user(username="digest-reader")
    client.force_login(user)
    return client


@pytest.fixture
def local_image(archive_file):
    directory = archive_file.parent / "images"
    directory.mkdir()
    key = hashlib.sha256(b"https://example.com/image.jpg").hexdigest()
    path = directory / f"{key}.jpg"
    path.write_bytes(b"\xff\xd8\xff\xd9")
    return path


def make_archive():
    def article(title):
        return {
            "title": title,
            "image_url": "https://example.com/image.jpg",
            "blocks": [
                {"kind": "paragraph", "runs": [
                    {"text": "Полный текст <script>alert(1)</script> "},
                    {"text": "ссылка", "url": "https://example.com/video"},
                ]},
                {"kind": "list", "items": [[{"text": "Пункт мероприятия"}]]},
            ],
        }

    # The loader must sort issues, regardless of the JSON order.
    return [
        {"period": "2026-10", "articles": [article("Октябрьская новость")]},
        {"period": "2026-11", "articles": [article("Ноябрьская новость")]},
    ]


def write_archive(path, data=None):
    path.write_text(
        json.dumps(make_archive() if data is None else data, ensure_ascii=False),
        encoding="utf-8",
    )


@pytest.mark.parametrize("route,args", [
    ("home", []),
    ("digest_detail", ["2026-11"]),
])
def test_digest_authentication_required(client, archive_file, route, args):
    write_archive(archive_file)
    response = client.get(reverse(route, args=args))
    assert response.status_code == 302
    assert reverse("login") in response.url
    assert "Ноябрьская новость" not in response.content.decode()


@pytest.mark.django_db
def test_home_lists_digests_newest_first(employee_client, archive_file):
    write_archive(archive_file)
    response = employee_client.get(reverse("home"))
    content = response.content.decode()
    assert response.status_code == 200
    assert content.index("Ноябрь 2026") < content.index("Октябрь 2026")
    assert "Ноябрьская новость" in content
    assert "Октябрьская новость" in content
    for period in ("2026-10", "2026-11"):
        assert reverse("digest_detail", args=[period]) in content
    assert "Корпоративные сервисы" in content
    assert reverse("tickets:list") in content
    assert "private" in response["Cache-Control"]
    assert "no-store" in response["Cache-Control"]


@pytest.mark.django_db
def test_detail_renders_safe_content(employee_client, archive_file, local_image):
    write_archive(archive_file)
    response = employee_client.get(reverse("digest_detail", args=["2026-11"]))
    content = response.content.decode()
    assert response.status_code == 200
    for value in ("Ноябрьская новость", "Пункт мероприятия", "Полный текст",
                  "https://example.com/video"):
        assert value in content
    assert "Октябрьская новость" not in content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert "<script>alert(1)</script>" not in content
    image_url = reverse("digest_image", args=["2026-11", 1])
    assert f'src="{image_url}"' in content
    assert content.index(f'src="{image_url}"') < content.index("<h2>Ноябрьская новость</h2>")
    assert 'loading="lazy"' in content
    assert "https://example.com/image.jpg" not in content
    assert 'rel="noopener noreferrer"' in content
    assert "private" in response["Cache-Control"]
    assert "no-store" in response["Cache-Control"]


@pytest.mark.django_db
def test_unknown_issue_returns_404(employee_client, archive_file):
    write_archive(archive_file)
    assert employee_client.get(reverse("digest_detail", args=["2026-09"])).status_code == 404


@pytest.mark.django_db
def test_home_without_archive(employee_client, archive_file):
    response = employee_client.get(reverse("home"))
    assert response.status_code == 200
    assert "Дайджесты пока не загружены." in response.content.decode()
    assert employee_client.get(reverse("digest_detail", args=["2026-11"])).status_code == 404


@pytest.mark.django_db
def test_bad_archive_does_not_break_home(employee_client, archive_file):
    archive_file.write_text("{", encoding="utf-8")
    response = employee_client.get(reverse("home"))
    assert response.status_code == 200
    assert "Не удалось загрузить дайджесты." in response.content.decode()
    assert reverse("tickets:list") in response.content.decode()


@pytest.mark.django_db
@pytest.mark.parametrize("bad_url", ["javascript:alert(1)", "//example.com", "https://user:pass@example.com"])
def test_unsafe_links_rejected(employee_client, archive_file, bad_url):
    data = make_archive()
    data[0]["articles"][0]["blocks"][0]["runs"][1]["url"] = bad_url
    write_archive(archive_file, data)
    response = employee_client.get(reverse("home"))
    assert response.status_code == 200
    assert "Не удалось загрузить дайджесты." in response.content.decode()
    assert employee_client.get(reverse("digest_detail", args=["2026-10"])).status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize("route,args", [
    ("home", []),
    ("digest_detail", ["2026-11"]),
])
def test_read_only(employee_client, archive_file, route, args):
    write_archive(archive_file)
    original = archive_file.read_bytes()
    response = employee_client.post(reverse(route, args=args), {"title": "Изменение"})
    assert response.status_code == 405
    assert archive_file.read_bytes() == original


@pytest.mark.django_db
def test_image_returns_original_bytes(employee_client, archive_file, local_image):
    write_archive(archive_file)
    response = employee_client.get(reverse("digest_image", args=["2026-11", 1]))
    assert response.status_code == 200
    assert response["Content-Type"] == "image/jpeg"
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "private" in response["Cache-Control"]
    assert "no-store" in response["Cache-Control"]
    try:
        assert b"".join(response.streaming_content) == local_image.read_bytes()
    finally:
        response.close()


def test_image_requires_authentication(client, archive_file, local_image):
    write_archive(archive_file)
    response = client.get(reverse("digest_image", args=["2026-11", 1]))
    assert response.status_code == 302
    assert reverse("login") in response.url


@pytest.mark.django_db
@pytest.mark.parametrize("period,position", [
    ("2026-11", 0), ("2026-11", 2), ("2026-09", 1),
])
def test_unknown_image_returns_404(employee_client, archive_file, local_image, period, position):
    write_archive(archive_file)
    response = employee_client.get(reverse("digest_image", args=[period, position]))
    assert response.status_code == 404


@pytest.mark.django_db
def test_missing_image_preserves_article(employee_client, archive_file):
    write_archive(archive_file)
    response = employee_client.get(reverse("digest_detail", args=["2026-11"]))
    content = response.content.decode()
    assert response.status_code == 200
    assert "Иллюстрация пока не загружена." in content
    assert "Ноябрьская новость" in content
    assert 'src="https://example.com/image.jpg"' not in content
    assert employee_client.get(reverse("digest_image", args=["2026-11", 1])).status_code == 404


@pytest.mark.django_db
def test_image_is_read_only(employee_client, archive_file, local_image):
    write_archive(archive_file)
    original = local_image.read_bytes()
    response = employee_client.post(reverse("digest_image", args=["2026-11", 1]))
    assert response.status_code == 405
    assert local_image.read_bytes() == original


def test_new_header_logo_on_login(client):
    response = client.get(reverse("login"))
    assert response.status_code == 200
    assert "/static/img/leovit-logo.webp" in response.content.decode()
    assert '<span class="brand-mark">L</span>' not in response.content.decode()
    path = finders.find("img/leovit-logo.webp")
    assert path is not None
    with open(path, "rb") as source:
        header = source.read(12)
    assert header[:4] == b"RIFF" and header[8:12] == b"WEBP"
