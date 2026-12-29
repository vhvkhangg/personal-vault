"""Root OAuth callback route for Gmail sign-in (outside `admin_view`)."""

from django.urls import path

from apps.finance.admin import mail_box

urlpatterns = [
    path("", mail_box.gmail_callback_view, name="finance-gmail-callback"),
]
