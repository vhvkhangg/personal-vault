"""The PRIVATE Reader search and vector controls."""

from typing import TYPE_CHECKING

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.assistant import selectors
from apps.assistant.adapters import default_embedder
from apps.assistant.models import Chunk
from apps.assistant.vectors import NOT_CONFIGURED, start_vectors, vector_status
from apps.reader.selectors import page_tree
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    ChunkAdminBase = admin.ModelAdmin[Chunk]
else:
    ChunkAdminBase = admin.ModelAdmin


@admin.register(Chunk)
class ChunkAdmin(ChunkAdminBase):
    list_display = ("number",)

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
        vectors = self.admin_site.admin_view(require_POST(self.vectors_view))
        return [
            path("search/", search, name="assistant_chunk_search"),
            path("vectors/", vectors, name="assistant_chunk_vectors"),
        ]

    def _private_mode(self, request: HttpRequest) -> PrivacyMode:
        mode = request_mode(request)
        if mode is not PrivacyMode.PRIVATE or not self.has_view_permission(request):
            raise PermissionDenied
        return mode

    def search_view(self, request: HttpRequest) -> HttpResponse:
        mode = self._private_mode(request)
        counts = selectors.index_counts(mode=mode)
        context = self.admin_site.each_context(request)
        context.update(
            tree=page_tree(mode=mode),
            is_nav_sidebar_enabled=False,
            chunks=f"{counts.chunks:,}".replace(",", " "),
            pages=f"{counts.pages:,}".replace(",", " "),
            with_vector=f"{counts.with_vector:,}".replace(",", " "),
            has_index=counts.chunks > 0,
            vector_status=vector_status(),
        )
        if request.method == "POST":
            query = request.POST.get("q", "")
            problem = selectors.query_message(query)
            if problem:
                context.update(q=query[:200], query_problem=problem)
            else:
                search = selectors.search_pages(query, mode=mode, embedder=default_embedder())
                context.update(q=query, search=search, note=selectors.note_for(search.words_only))
        return TemplateResponse(request, "assistant/search.html", context)

    def vectors_view(self, request: HttpRequest) -> HttpResponse:
        self._private_mode(request)
        if settings.OLLAMA_URL is None:
            self.message_user(request, NOT_CONFIGURED, level=messages.ERROR)
        else:
            start_vectors()
            self.message_user(request, "Đang tính vector ở nền. Tải lại trang để xem tiến độ.")
        return HttpResponseRedirect(reverse("admin:assistant_chunk_search"))
