from django.contrib.auth.decorators import login_required
from django.shortcuts import render

from .demo import FAQ_ITEMS, NEW_EMPLOYEE_TOPICS


@login_required
def index(request):
    return render(request, "helpdesk/index.html")


@login_required
def new_employee(request):
    return render(
        request,
        "helpdesk/new_employee.html",
        {"topics": NEW_EMPLOYEE_TOPICS},
    )


@login_required
def faq(request):
    return render(
        request,
        "helpdesk/faq.html",
        {"faq_items": FAQ_ITEMS},
    )
