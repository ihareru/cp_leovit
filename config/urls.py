from django.contrib import admin
from django.urls import include, path

from apps.core import views as core_views
from apps.forms import views as forms_views


urlpatterns = [
    path(
        "admin/",
        admin.site.urls,
    ),
    path("", include("apps.digest.urls")),
    path(
        "tickets/",
        include("apps.tickets.urls"),
    ),
    path(
        "forms/",
        forms_views.index,
        name="forms",
    ),
    path("contacts/", include("apps.contacts.urls")),
    path("help/", include("apps.helpdesk.urls")),
    path(
        "access/",
        include("apps.access.urls"),
    ),
    path(
        "accounts/",
        include("apps.accounts.urls"),
    ),
]

handler404 = "apps.core.error_views.page_not_found"
handler403 = "apps.core.error_views.permission_denied"
