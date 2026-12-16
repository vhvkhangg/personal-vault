"""The PRIVATE Reader search, lookup and vector controls."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.assistant import selectors
from apps.assistant.adapters import default_embedder
from apps.assistant.lookups import DIRECTION_TEXTS, REASON_TEXTS, lookup_page
from apps.assistant.models import Chunk
from apps.assistant.vectors import NOT_CONFIGURED, start_vectors, vector_status
from apps.reader.selectors import PageNotFound, page_tree
from apps.vault.services import rebuild_search_index
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    ChunkAdminBase = admin.ModelAdmin[Chunk]
else:
    ChunkAdminBase = admin.ModelAdmin


@admin.register(Chunk)
class ChunkAdmin(ChunkAdminBase):
    def has_module_permission(self, request: HttpRequest) -> bool:
        return False

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Chunk | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Chunk | None = None) -> bool:
        return False

    def get_urls(self) -> list[URLPattern]:
        search = self.admin_site.admin_view(require_http_methods(["GET", "POST"])(self.search_view))
        lookup = self.admin_site.admin_view(require_http_methods(["GET"])(self.lookup_view))
        vectors = self.admin_site.admin_view(require_POST(self.vectors_view))
        reindex = self.admin_site.admin_view(require_POST(self.reindex_view))
        return [
            path("search/", search, name="assistant_chunk_search"),
            path("lookup/<uuid:page_id>/", lookup, name="assistant_chunk_lookup"),
            path("vectors/", vectors, name="assistant_chunk_vectors"),
            path("reindex/", reindex, name="assistant_chunk_reindex"),
        ]

    def _private_mode(self, request: HttpRequest) -> PrivacyMode:
        mode = request_mode(request)
        if mode is not PrivacyMode.PRIVATE or not self.has_view_permission(request):
            raise PermissionDenied
        return mode

    def search_view(self, request: HttpRequest) -> HttpResponse:
        mode = self._private_mode(request)
        try:
            scope = selectors.SearchScope(request.POST.get("scope", selectors.SearchScope.ALL))
        except ValueError:
            scope = selectors.SearchScope.ALL
        counts = selectors.index_counts(mode=mode)
        context = self.admin_site.each_context(request)
        context.update(
            tree=page_tree(mode=mode),
            is_nav_sidebar_enabled=False,
            chunks=f"{counts.chunks:,}".replace(",", " "),
            pages=f"{counts.pages:,}".replace(",", " "),
            entries=f"{counts.entries:,}".replace(",", " "),
            with_vector=f"{counts.with_vector:,}".replace(",", " "),
            has_index=counts.chunks > 0,
            vector_status=vector_status(),
            scope=scope,
        )
        if request.method == "POST":
            query = request.POST.get("q", "")
            problem = selectors.query_message(query)
            if problem:
                context.update(q=query[:200], query_problem=problem)
            else:
                search = selectors.search_vault(
                    query,
                    mode=mode,
                    embedder=default_embedder(),
                    scope=scope,
                )
                context.update(
                    q=query,
                    search=search,
                    note=selectors.note_for(search.words_only),
                    empty_message=selectors.empty_message(scope),
                    results=[(hit, _hit_url(hit)) for hit in search.results],
                )
        return TemplateResponse(request, "assistant/search.html", context)

    def lookup_view(self, request: HttpRequest, page_id: UUID) -> HttpResponse:
        mode = self._private_mode(request)
        context = self.admin_site.each_context(request)
        context.update(tree=page_tree(mode=mode), is_nav_sidebar_enabled=False)
        try:
            lookup = lookup_page(page_id, mode=mode)
        except PageNotFound:
            context["page_gone"] = True
            return TemplateResponse(request, "reader/read.html", context, status=404)

        page = lookup.page
        first = lookup.first
        context.update(
            page=page,
            folders=page.folder.split("/") if page.folder else [],
            lookup=lookup,
            first=first,
            first_reason=REASON_TEXTS[first.reason].format(name=first.name) if first else "",
            related=[(row, DIRECTION_TEXTS[row.direction]) for row in lookup.related],
        )
        return TemplateResponse(request, "assistant/lookup.html", context)

    def vectors_view(self, request: HttpRequest) -> HttpResponse:
        self._private_mode(request)
        if settings.OLLAMA_URL is None:
            self.message_user(request, NOT_CONFIGURED, level=messages.ERROR)
        else:
            start_vectors()
            self.message_user(request, "Đang tính vector ở nền. Tải lại trang để xem tiến độ.")
        return HttpResponseRedirect(reverse("admin:assistant_chunk_search"))

    def reindex_view(self, request: HttpRequest) -> HttpResponse:
        self._private_mode(request)
        rebuild_search_index()
        self.message_user(
            request, "Đã cập nhật chỉ mục của truyện, phim và địa điểm. Vector được tính ở nền."
        )
        return HttpResponseRedirect(reverse("admin:assistant_chunk_search"))


def _hit_url(hit: selectors.SearchHit) -> str:
    if hit.kind == "page":
        url = reverse("admin:reader_page_read", args=[hit.id])
        return f"{url}#{hit.anchor}" if hit.anchor else url
    app_label, model_name = hit.kind.split(".", 1)
    return reverse(f"admin:{app_label}_{model_name}_change", args=[hit.id])
