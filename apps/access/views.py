from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from .resources import get_demo_resources


@login_required
def resource_list(request):
    return render(
        request,
        "access/resource_list.html",
        {"resources": get_demo_resources()},
    )
