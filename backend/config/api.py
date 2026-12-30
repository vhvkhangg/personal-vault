"""Root of the HTTP API. Each app mounts its ninja Router here.

Fail-closed: every operation requires a logged-in session (which also enforces CSRF on
unsafe methods) unless it opts out with `auth=None`. The docs need a staff login.
"""

from __future__ import annotations

from django.contrib.admin.views.decorators import staff_member_required
from django.http import HttpRequest, HttpResponse
from ninja import NinjaAPI, Schema
from ninja.security import django_auth

from apps.assistant import answers
from apps.assistant.api import assistant_router
from apps.collection.api import held_in_router
from apps.collection.api import items_router as collection_items_router
from apps.collection.api import router as collections_router
from apps.feed.api import feed_router
from apps.fiction.api import chapters_router
from apps.fiction.api import router as fiction_router
from apps.film.api import episodes_router
from apps.film.api import router as film_router
from apps.finance.api import (
    bank_mail_router,
    budgets_router,
    categories_router,
    ledger_router,
    recurring_router,
    wallets_router,
)
from apps.finance.services import (
    MailForeignAmountUnchanged,
    MailOtherCurrency,
    MailReadBusy,
)
from apps.knowledge.api import router as notes_router
from apps.location.api import provinces_router
from apps.location.api import router as places_router
from apps.location.services import WardNotInProvince
from apps.media.api import router as media_router
from apps.media.errors import CheckRunning, FileError, MediaFileMissing
from apps.people.api import (
    accounts_router,
    credits_router,
    decisions_router,
    platforms_router,
    works_router,
)
from apps.people.api import router as people_router
from apps.portability.api import router as export_router
from apps.reader.api import reader_router
from apps.reader.selectors import PageNotFound
from apps.sync.services import SyncError
from apps.users.api import privacy_router
from apps.users.api import router as auth_router
from apps.vault.api import (
    arcs_router,
    dedup_router,
    names_router,
    reference_router,
    search_router,
    tags_router,
    trash_router,
)
from apps.vault.api import router as entries_router
from apps.vault.selectors import NotFoundError, VaultError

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
api.add_router("/names", names_router)
api.add_router("/arcs", arcs_router)
api.add_router("/tags", tags_router)
api.add_router("/trash", trash_router)
api.add_router("/search", search_router)
api.add_router("/reference", reference_router)
api.add_router("/fiction", fiction_router)
api.add_router("/chapters", chapters_router)
api.add_router("/film", film_router)
api.add_router("/episodes", episodes_router)
api.add_router("/export", export_router)
api.add_router("/people", people_router)
api.add_router("/accounts", accounts_router)
api.add_router("/platforms", platforms_router)
api.add_router("/decisions", decisions_router)
api.add_router("/works", works_router)
api.add_router("/credits", credits_router)
api.add_router("/wallets", wallets_router)
api.add_router("/categories", categories_router)
api.add_router("/ledger", ledger_router)
api.add_router("/budgets", budgets_router)
api.add_router("/recurring", recurring_router)
api.add_router("/bank-mail", bank_mail_router)
api.add_router("/notes", notes_router)
api.add_router("/collections", collections_router)
api.add_router("/collection-items", collection_items_router)
api.add_router("/entries", held_in_router)
api.add_router("/media", media_router)
api.add_router("/places", places_router)
api.add_router("/provinces", provinces_router)
api.add_router("/feed", feed_router)
api.add_router("/reader", reader_router)
api.add_router("/assistant", assistant_router)


# Domain errors → HTTP, in one place (.claude/rules/backend.md). The most specific
# handler wins (ninja walks the exception's class hierarchy).
NOT_FOUND = {"detail": NotFoundError.public_message}


@api.exception_handler(PageNotFound)
@api.exception_handler(NotFoundError)
def not_found(request: HttpRequest, exc: NotFoundError | PageNotFound) -> HttpResponse:
    # Hidden and missing records get the same answer (docs/privacy.md).
    return api.create_response(request, NOT_FOUND, status=404)


@api.exception_handler(answers.AnswerNotFound)
@api.exception_handler(answers.AnswerBusy)
@api.exception_handler(answers.InvalidQuestion)
def answer_error(
    request: HttpRequest, exc: answers.AnswerNotFound | answers.AnswerBusy | answers.InvalidQuestion
) -> HttpResponse:
    match exc:
        case answers.AnswerNotFound():
            status, detail = 404, answers.GONE
        case answers.AnswerBusy():
            status, detail = 409, answers.BUSY
        case answers.InvalidQuestion():
            status, detail = 422, str(exc)
    return api.create_response(request, {"detail": detail}, status=status)


@api.exception_handler(VaultError)
def refused(request: HttpRequest, exc: VaultError) -> HttpResponse:
    # A fixed text per error class, never a value of the record (docs/privacy.md).
    return api.create_response(request, {"detail": type(exc).public_message}, status=400)


@api.exception_handler(WardNotInProvince)
def mismatched_address(request: HttpRequest, exc: WardNotInProvince) -> HttpResponse:
    # The province named by this error comes from the official public list.
    return api.create_response(request, {"detail": exc.public_message}, status=400)


@api.exception_handler(MailReadBusy)
@api.exception_handler(CheckRunning)
def already_at_work(request: HttpRequest, exc: MailReadBusy | CheckRunning) -> HttpResponse:
    return api.create_response(request, {"detail": type(exc).public_message}, status=409)


@api.exception_handler(MailForeignAmountUnchanged)
@api.exception_handler(MailOtherCurrency)
def mismatched_mail_currency(
    request: HttpRequest, exc: MailOtherCurrency | MailForeignAmountUnchanged
) -> HttpResponse:
    # Currency codes and mail amounts come from public finance data, never NSFW data.
    return api.create_response(request, {"detail": exc.public_message}, status=400)


@api.exception_handler(FileError)
def media_file_error(request: HttpRequest, exc: FileError) -> HttpResponse:
    return api.create_response(
        request, {"detail": exc.public_message, "file": exc.file_name}, status=400
    )


@api.exception_handler(MediaFileMissing)
def media_file_missing(request: HttpRequest, exc: MediaFileMissing) -> HttpResponse:
    return api.create_response(request, {"detail": exc.public_message}, status=404)


@api.exception_handler(SyncError)
def sync_error(request: HttpRequest, exc: SyncError) -> HttpResponse:
    return api.create_response(request, {"detail": exc.public_message}, status=400)


class HealthOut(Schema):
    status: str


@api.get("/health", response=HealthOut, auth=None, summary="Liveness check")
def health(request: HttpRequest) -> HealthOut:
    return HealthOut(status="ok")
