from django.urls import path

from . import views


app_name = "helpdesk"

urlpatterns = [
    path("", views.index, name="index"),
    path("new-employee/", views.new_employee, name="new_employee"),
    path("faq/", views.faq, name="faq"),
]
