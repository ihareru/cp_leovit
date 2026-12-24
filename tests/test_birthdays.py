import json

import pytest
from django.contrib.staticfiles import finders
from django.urls import reverse


@pytest.fixture
def archive(settings, tmp_path):
    settings.PRIVATE_UPLOAD_ROOT = tmp_path
    directory = tmp_path / "birthdays"
    (directory / "images").mkdir(parents=True)
    return directory / "birthdays.json"


@pytest.fixture
def employee(client, django_user_model):
    client.force_login(django_user_model.objects.create_user(username="birthday-reader"))
    return client


def make_cards():
    def card(day, name):
        return {
            "id": f"{day}-1",
            "date": day,
            "name": name,
            "position": "Должность",
            "paragraphs": ["Поздравляем!", "Текст <script>alert(1)</script>"],
            "signature": "С уважением,\nОтдел персонала",
            "images": [
                {"filename": "banner.png", "placement": "banner", "alt": ""},
                {"filename": "picture.jpg", "placement": "left", "alt": "Иллюстрация"},
                {"filename": "picture-2.jpg", "placement": "right", "alt": "Иллюстрация"},
            ],
        }
    return [
        card("2026-10-26", "Сотрудник Октябрь"),
        card("2026-12-14", "Сотрудник Декабрь"),
        card("2026-11-10", "Сотрудник Ноябрь"),
    ]


def write_cards(path, cards=None):
    path.write_text(json.dumps(make_cards() if cards is None else cards, ensure_ascii=False), encoding="utf-8")


@pytest.fixture
def images(archive):
    directory = archive.parent / "images"
    files = {
        "banner.png": b"\x89PNG\r\n\x1a\n",
        "picture.jpg": b"\xff\xd8\xff\xd9",
        "picture-2.jpg": b"\xff\xd8\xff\xd9",
    }
    for name, content in files.items():
        (directory / name).write_bytes(content)
    return files


def write_digest(root):
    path = root / "digest" / "digests.json"
    path.parent.mkdir()
    path.write_text(json.dumps([
        {"period": "2026-11", "articles": [{"title": "Новость компании", "blocks": [
            {"kind": "paragraph", "runs": [{"text": "Новость"}]}
        ]}]}
    ], ensure_ascii=False), encoding="utf-8")


@pytest.mark.django_db
def test_home_shows_greetings_and_digests(employee, archive, images):
    write_cards(archive)
    write_digest(archive.parent.parent)
    response = employee.get(reverse("home"))
    content = response.content.decode()
    assert response.status_code == 200
    assert content.index("Сотрудник Декабрь") < content.index("Сотрудник Ноябрь") < content.index("Сотрудник Октябрь")
    assert content.index("Поздравления с днём рождения") < content.index("Дайджесты новостей")
    for day, date_text in [
        ("2026-12-14", "14 декабря 2026 г."),
        ("2026-11-10", "10 ноября 2026 г."),
        ("2026-10-26", "26 октября 2026 г."),
    ]:
        assert date_text in content
        for position in range(1, 4):
            url = reverse("birthday_image", args=[f"{day}-1", position])
            assert f'src="{url}"' in content
    assert "Должность" in content
    assert "Отдел персонала" in content
    assert "Новость компании" in content
    assert reverse("tickets:list") in content
    assert "&lt;script&gt;alert(1)&lt;/script&gt;" in content
    assert "<script>alert(1)</script>" not in content
    assert "no-store" in response["Cache-Control"]


@pytest.mark.django_db
@pytest.mark.parametrize("position,filename,mime", [
    (1, "banner.png", "image/png"),
    (2, "picture.jpg", "image/jpeg"),
    (3, "picture-2.jpg", "image/jpeg"),
])
def test_private_image_original_bytes(employee, archive, images, position, filename, mime):
    write_cards(archive)
    response = employee.get(reverse("birthday_image", args=["2026-12-14-1", position]))
    assert response.status_code == 200
    assert response["Content-Type"] == mime
    assert response["X-Content-Type-Options"] == "nosniff"
    assert "no-store" in response["Cache-Control"]
    assert "private" in response["Cache-Control"]
    try:
        assert b"".join(response.streaming_content) == images[filename]
    finally:
        response.close()
    assert finders.find("birthdays/images/" + filename) is None


def test_anonymous_cannot_view_greetings(client, archive, images):
    write_cards(archive)
    for url in (reverse("home"), reverse("birthday_image", args=["2026-12-14-1", 1])):
        response = client.get(url)
        assert response.status_code == 302
        assert reverse("login") in response.url


@pytest.mark.django_db
@pytest.mark.parametrize("card_id,position", [
    ("not-found", 1), ("2026-12-14-1", 0), ("2026-12-14-1", 4),
])
def test_unlisted_image_404(employee, archive, images, card_id, position):
    write_cards(archive)
    assert employee.get(reverse("birthday_image", args=[card_id, position])).status_code == 404


@pytest.mark.django_db
def test_missing_archive_does_not_break_home(employee, archive):
    write_digest(archive.parent.parent)
    response = employee.get(reverse("home"))
    assert response.status_code == 200
    assert "Дайджесты новостей" in response.content.decode()
    assert "Поздравления с днём рождения" not in response.content.decode()


@pytest.mark.django_db
def test_missing_image_preserves_text(employee, archive):
    write_cards(archive)
    response = employee.get(reverse("home"))
    assert response.status_code == 200
    assert "Сотрудник Декабрь" in response.content.decode()
    url = reverse("birthday_image", args=["2026-12-14-1", 1])
    assert f'src="{url}"' not in response.content.decode()
    assert employee.get(url).status_code == 404


@pytest.mark.django_db
@pytest.mark.parametrize("bad_data", ["bad-json", "date", "filename", "duplicate", "placement"])
def test_invalid_archive_does_not_break_digests(employee, archive, images, bad_data):
    write_digest(archive.parent.parent)
    cards = make_cards()
    if bad_data == "bad-json":
        archive.write_text("{", encoding="utf-8")
    else:
        if bad_data == "date":
            cards[0]["date"] = "2026-02-30"
        elif bad_data == "filename":
            cards[0]["images"][0]["filename"] = "../secret.png"
        elif bad_data == "duplicate":
            cards.append(cards[0])
        else:
            cards[0]["images"][0]["placement"] = []
        write_cards(archive, cards)
    response = employee.get(reverse("home"))
    assert response.status_code == 200
    assert "Не удалось загрузить поздравления." in response.content.decode()
    assert "Новость компании" in response.content.decode()
    assert employee.get(reverse("birthday_image", args=["2026-12-14-1", 1])).status_code == 404


@pytest.mark.django_db
def test_bad_digest_does_not_break_greetings(employee, archive, images):
    write_cards(archive)
    write_digest(archive.parent.parent)
    (archive.parent.parent / "digest" / "digests.json").write_text("{", encoding="utf-8")
    response = employee.get(reverse("home"))
    assert response.status_code == 200
    assert "Сотрудник Декабрь" in response.content.decode()
    assert "Не удалось загрузить дайджесты." in response.content.decode()


@pytest.mark.django_db
def test_greetings_are_read_only(employee, archive, images):
    write_cards(archive)
    original = archive.read_bytes()
    for url in (reverse("home"), reverse("birthday_image", args=["2026-12-14-1", 1])):
        assert employee.post(url, {"name": "Изменение"}).status_code == 405
    assert archive.read_bytes() == original
