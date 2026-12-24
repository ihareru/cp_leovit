"""Read the temporary birthday greetings from private, non-versioned storage."""
import json
import re
from datetime import date
from pathlib import Path

from django.conf import settings


IMAGE_TYPES = {".jpg": "image/jpeg", ".png": "image/png"}
PLACEMENTS = ("banner", "left", "right")


def _require(condition):
    if not condition:
        raise ValueError("Invalid birthday archive structure")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def birthday_image_path(image):
    """Only serve named image files inside the private birthday image directory."""
    filename = image.get("filename")
    if not isinstance(filename, str) or not re.fullmatch(
        r"[a-z0-9][a-z0-9_-]{0,100}\.(?:jpg|png)", filename
    ):
        return None
    directory = Path(settings.PRIVATE_UPLOAD_ROOT) / "birthdays" / "images"
    path = directory / filename
    try:
        if path.resolve().parent != directory.resolve():
            return None
    except (OSError, RuntimeError):
        return None
    return path


def load_birthdays():
    path = Path(settings.PRIVATE_UPLOAD_ROOT) / "birthdays" / "birthdays.json"
    with path.open(encoding="utf-8") as source:
        data = json.load(source)

    _require(isinstance(data, list))
    ids = set()
    for card in data:
        _require(isinstance(card, dict))
        card_id = card.get("id")
        _require(
            isinstance(card_id, str)
            and re.fullmatch(r"[a-z0-9][a-z0-9_-]{0,79}", card_id)
            and card_id not in ids
        )
        ids.add(card_id)
        raw_date = card.get("date")
        _require(isinstance(raw_date, str) and re.fullmatch(r"[0-9]{4}-[0-9]{2}-[0-9]{2}", raw_date))
        card["date"] = date.fromisoformat(raw_date)
        _require(_text(card.get("name")) and _text(card.get("position")))
        paragraphs = card.get("paragraphs")
        _require(isinstance(paragraphs, list) and bool(paragraphs) and all(map(_text, paragraphs)))
        _require(_text(card.get("signature")))

        images = card.get("images", [])
        _require(isinstance(images, list))
        used = set()
        for placement in PLACEMENTS:
            card.pop(f"{placement}_image", None)
        for index, image in enumerate(images, start=1):
            _require(isinstance(image, dict))
            placement = image.get("placement")
            _require(isinstance(placement, str) and placement in PLACEMENTS and placement not in used)
            used.add(placement)
            _require(isinstance(image.get("alt"), str))
            path = birthday_image_path(image)
            _require(path is not None)
            image["position"] = index
            try:
                image["available"] = path.is_file()
            except OSError:
                image["available"] = False
            if image["available"]:
                card[f"{placement}_image"] = image
        card["images"] = images

    return sorted(data, key=lambda card: card["date"], reverse=True)
