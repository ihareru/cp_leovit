from django.core.exceptions import PermissionDenied
from django.shortcuts import render

from apps.forms.permissions import can_access_forms


def index(request):
    if not can_access_forms(request.user):
        raise PermissionDenied(
            "У вас нет доступа к разделу Формы."
        )

    return render(request, "forms/index.html")
