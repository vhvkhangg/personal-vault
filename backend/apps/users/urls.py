from django.urls import path

from apps.users import views

urlpatterns = [
    path("unlock/", views.unlock_view, name="privacy-unlock"),
    path("pin/", views.set_pin_view, name="privacy-set-pin"),
    path("lock/", views.lock_view, name="privacy-lock"),
]
