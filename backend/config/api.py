"""Root of the HTTP API. Each app mounts its ninja Router here.

Fail-closed: every operation requires a logged-in session (which also enforces CSRF on
unsafe methods) unless it opts out with `auth=None`. The docs need a staff login.
"""

from __future__ import annotations

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpRequest
from ninja import NinjaAPI, Schema
from ninja.security import django_auth

from apps.users.api import privacy_router
from apps.users.api import router as auth_router
from apps.vault.api import router as entries_router

api = NinjaAPI(
    title="Personal Vault API",
    version="0.1.0",
    urls_namespace="api",  # stable names for reverse(), independent of the version
    auth=django_auth,
    docs_decorator=staff_member_required,
)

# Operations reachable without login. Keep this list tiny; a test enforces it.
ANONYMOUS_OPERATIONS = frozenset(  # OpenAPI operationIds
    {"config_api_health", "apps_users_api_csrf", "apps_users_api_login_view"}
)

api.add_router("/auth/", auth_router)
api.add_router("/privacy/", privacy_router)
api.add_router("/entries", entries_router)


class HealthOut(Schema):
    status: str


@api.get("/health", response=HealthOut, auth=None, summary="Liveness check")
def health(request: HttpRequest) -> HealthOut:
    return HealthOut(status="ok")
