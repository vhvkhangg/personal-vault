from django.contrib import admin
from django.urls import include, path

from config.api import api

urlpatterns = [
    path("admin/import/", include("apps.portability.admin_urls")),
    path("admin/", admin.site.urls),
    path("api/", api.urls),
    path("privacy/", include("apps.users.urls")),
]
