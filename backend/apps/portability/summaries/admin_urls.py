"""Admin-only URLs for AI summaries."""

from django.contrib import admin
from django.urls import path

from apps.portability.summaries import admin_views

app_name = "summaries"
urlpatterns = [
    path("<uuid:entry_id>/", admin.site.admin_view(admin_views.page_view), name="page"),
    path("<uuid:entry_id>/text/", admin.site.admin_view(admin_views.text_view), name="text"),
    path("<uuid:entry_id>/export/", admin.site.admin_view(admin_views.export_view), name="export"),
]
