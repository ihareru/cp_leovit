import logging

from django.contrib.auth.decorators import login_required
from django.http import FileResponse, Http404
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .birthdays import IMAGE_TYPES, birthday_image_path, load_birthdays
from .demo import digest_image_path, load_digests


logger = logging.getLogger(__name__)


@never_cache
@login_required
@require_safe
def home(request):
    error = ""
    try:
        digests = load_digests()
    except FileNotFoundError:
        digests = []
    except (OSError, ValueError):
        logger.warning("Unable to read the private digest archive.")
        digests = []
        error = "Не удалось загрузить дайджесты."

    birthday_error = ""
    try:
        birthdays = load_birthdays()
    except FileNotFoundError:
        birthdays = []
    except (OSError, ValueError):
        logger.warning("Unable to read the private birthday archive.")
        birthdays = []
        birthday_error = "Не удалось загрузить поздравления."

    return render(
        request,
        "core/home.html",
        {
            "digests": digests,
            "digest_error": error,
            "birthdays": birthdays,
            "birthday_error": birthday_error,
        },
    )


def _get_digest(period):
    try:
        digests = load_digests()
    except FileNotFoundError:
        digests = []
    except (OSError, ValueError):
        logger.warning("Unable to read the private digest archive.")
        digests = []

    for digest in digests:
        if digest["period"] == period:
            return digest
    raise Http404


@never_cache
@login_required
@require_safe
def detail(request, period):
    digest = _get_digest(period)
    for article in digest["articles"]:
        path = digest_image_path(article)
        try:
            article["image_available"] = path is not None and path.is_file()
        except OSError:
            article["image_available"] = False
    return render(request, "digest/detail.html", {"digest": digest})


@never_cache
@login_required
@require_safe
def image(request, period, position):
    digest = _get_digest(period)
    articles = digest["articles"]
    if not 1 <= position <= len(articles):
        raise Http404

    path = digest_image_path(articles[position - 1])
    if path is None:
        raise Http404
    try:
        source = path.open("rb")
    except OSError as exc:
        raise Http404 from exc

    response = FileResponse(source, content_type="image/jpeg")
    response["X-Content-Type-Options"] = "nosniff"
    return response


@never_cache
@login_required
@require_safe
def birthday_image(request, card_id, position):
    try:
        birthdays = load_birthdays()
    except (OSError, ValueError) as exc:
        raise Http404 from exc

    card = next((card for card in birthdays if card["id"] == card_id), None)
    if card is None or not 1 <= position <= len(card["images"]):
        raise Http404

    image = card["images"][position - 1]
    path = birthday_image_path(image)
    if path is None or not image["available"]:
        raise Http404
    try:
        source = path.open("rb")
    except OSError as exc:
        raise Http404 from exc

    response = FileResponse(source, content_type=IMAGE_TYPES[path.suffix])
    response["X-Content-Type-Options"] = "nosniff"
    return response
