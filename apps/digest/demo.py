"""Read the temporary news archive from private, non-versioned storage."""
import hashlib
import json
import re
from pathlib import Path
from urllib.parse import urlsplit

from django.conf import settings


MONTHS = (
    "Январь", "Февраль", "Март", "Апрель", "Май", "Июнь",
    "Июль", "Август", "Сентябрь", "Октябрь", "Ноябрь", "Декабрь",
)


def _require(condition):
    if not condition:
        raise ValueError("Invalid digest structure")


def _text(value):
    return isinstance(value, str) and bool(value.strip())


def _https_url(value):
    if not _text(value) or any(c.isspace() or ord(c) < 32 for c in value):
        return False
    try:
        parts = urlsplit(value)
        return (
            parts.scheme == "https"
            and bool(parts.hostname)
            and parts.username is None
            and parts.password is None
            and "\\" not in value
        )
    except ValueError:
        return False


def _validate_runs(runs):
    _require(isinstance(runs, list) and bool(runs))
    for run in runs:
        _require(isinstance(run, dict) and _text(run.get("text")))
        if "url" in run:
            _require(_https_url(run["url"]))


def _validate_links(links):
    _require(isinstance(links, list))
    for link in links:
        _require(
            isinstance(link, dict)
            and _text(link.get("text"))
            and _https_url(link.get("url"))
        )


def digest_image_path(article):
    """Use a fixed storage key derived from the validated original URL."""
    url = article.get("image_url")
    if not url:
        return None
    key = hashlib.sha256(url.encode("utf-8")).hexdigest()
    return Path(settings.PRIVATE_UPLOAD_ROOT) / "digest" / "images" / f"{key}.jpg"


def load_digests():
    path = Path(settings.PRIVATE_UPLOAD_ROOT) / "digest" / "digests.json"
    with path.open(encoding="utf-8") as source:
        data = json.load(source)

    _require(isinstance(data, list))
    periods = set()
    for digest in data:
        _require(isinstance(digest, dict))
        period = digest.get("period")
        _require(
            isinstance(period, str)
            and re.fullmatch(r"[0-9]{4}-(0[1-9]|1[0-2])", period)
            and period[:4] != "0000"
            and period not in periods
        )
        periods.add(period)
        year, month = period.split("-")
        digest["label"] = f"{MONTHS[int(month) - 1]} {year}"
        articles = digest.get("articles")
        _require(isinstance(articles, list) and bool(articles))
        for article in articles:
            _require(isinstance(article, dict) and _text(article.get("title")))
            if "image_url" in article:
                _require(_https_url(article["image_url"]))
            blocks = article.get("blocks")
            _require(isinstance(blocks, list) and bool(blocks))
            for block in blocks:
                _require(isinstance(block, dict))
                kind = block.get("kind")
                if kind == "paragraph":
                    _validate_runs(block.get("runs"))
                elif kind == "list":
                    items = block.get("items")
                    _require(isinstance(items, list) and bool(items))
                    for item in items:
                        _validate_runs(item)
                else:
                    raise ValueError("Invalid digest block")
        _validate_links(digest.get("links", []))

    return sorted(data, key=lambda digest: digest["period"], reverse=True)
