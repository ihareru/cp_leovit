from django.contrib import admin
from django.urls import include, path

from apps.access import views as access_views
from apps.core import views as core_views
from apps.forms import views as forms_views
from apps.contacts import views as contacts_views



urlpatterns = [
    path(
        "admin/",
        admin.site.urls,
    ),
    path(
        "",
        core_views.home,
        name="home",
    ),
    path(
        "tickets/",
        include("apps.tickets.urls"),
    ),
    path(
        "forms/",
        forms_views.index,
        name="forms",
    ),
    path(
        "contacts/",
        contacts_views.phonebook,
        name="contacts",
    ),
    path(
        "access/",
        access_views.resource_list,
        name="access",
    ),
    path(
        "accounts/",
        include("apps.accounts.urls"),
    ),
]

handler404 = "apps.core.error_views.page_not_found"
handler403 = "apps.core.error_views.permission_denied"
