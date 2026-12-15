"""Admin-only URLs for portability imports."""

from django.contrib import admin
from django.urls import path

from apps.portability import admin_views

app_name = "portability"
urlpatterns = [
    path("<slug:module>/", admin.site.admin_view(admin_views.import_view), name="import"),
    path(
        "<slug:module>/template.csv",
        admin.site.admin_view(admin_views.template_view),
        name="template",
    ),
    path(
        "<slug:module>/trash/<uuid:entry_id>/",
        admin.site.admin_view(admin_views.trash_match_view),
        name="trash_match",
    ),
]
