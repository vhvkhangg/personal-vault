"""Root of the HTTP API. Each app mounts its ninja Router here.

Fail-closed: every operation requires a logged-in session (which also enforces CSRF on
unsafe methods) unless it opts out with `auth=None`. The docs need a staff login.
"""

from __future__ import annotations

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpRequest, HttpResponse
from ninja import NinjaAPI, Schema
from ninja.security import django_auth

from apps.users.api import privacy_router
from apps.users.api import router as auth_router
from apps.vault.api import (
    dedup_router,
    reference_router,
    search_router,
    tags_router,
    trash_router,
)
from apps.vault.api import router as entries_router
from apps.vault.selectors import EntryNotFound, TagNotFound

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
api.add_router("/dedup", dedup_router)
api.add_router("/tags", tags_router)
api.add_router("/trash", trash_router)
api.add_router("/search", search_router)
api.add_router("/reference", reference_router)


# Domain errors → HTTP, in one place (.claude/rules/backend.md).
NOT_FOUND = {"detail": "Not found."}


@api.exception_handler(EntryNotFound)
@api.exception_handler(TagNotFound)
def not_found(request: HttpRequest, exc: Exception) -> HttpResponse:
    # Hidden and missing records get the same answer (docs/privacy.md).
    return api.create_response(request, NOT_FOUND, status=404)


class HealthOut(Schema):
    status: str


@api.get("/health", response=HealthOut, auth=None, summary="Liveness check")
def health(request: HttpRequest) -> HealthOut:
    return HealthOut(status="ok")
