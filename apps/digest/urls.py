from django.urls import path

from . import views


urlpatterns = [
    path("", views.home, name="home"),
    path(
        "birthdays/<slug:card_id>/image/<int:position>/",
        views.birthday_image,
        name="birthday_image",
    ),
    path("digest/<slug:period>/", views.detail, name="digest_detail"),
    path("digest/<slug:period>/image/<int:position>/", views.image, name="digest_image"),
]
