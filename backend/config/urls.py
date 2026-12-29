from django.contrib import admin
from django.urls import include, path

from config.api import api

# Read once: ninja builds and checks the routes on each read.
api_patterns, api_app_name, api_namespace = api.urls

urlpatterns = [
    path("", include("apps.finance.urls")),
    path("admin/import/", include("apps.portability.admin_urls")),
    path("admin/summaries/", include("apps.portability.summaries.admin_urls")),
    path("admin/trash/", include("apps.vault.admin_trash")),
    path("admin/", admin.site.urls),
    # The NSFW section: the same routes, and `PrivacyModeMiddleware` tells them apart by path.
    path("api/nsfw/", (api_patterns, api_app_name, "api-nsfw")),
    path("api/", (api_patterns, api_app_name, api_namespace)),
    path("privacy/", include("apps.users.urls")),
]
