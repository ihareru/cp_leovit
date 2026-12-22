import logging

from django.contrib.auth.decorators import login_required
from django.shortcuts import render
from django.views.decorators.cache import never_cache
from django.views.decorators.http import require_safe

from .phonebook import load_phonebook


logger = logging.getLogger(__name__)


@never_cache
@login_required
@require_safe
def phonebook(request):
    error = ""
    try:
        directory = load_phonebook()
    except FileNotFoundError:
        directory = None
    except (OSError, ValueError):
        logger.warning("Unable to read the private contacts directory.")
        directory = None
        error = "Не удалось загрузить телефонный справочник."

    return render(
        request,
        "contacts/phonebook.html",
        {"directory": directory, "directory_error": error},
    )
