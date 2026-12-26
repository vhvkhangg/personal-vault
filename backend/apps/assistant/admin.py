"""The admin's Reader search, lookup and vector controls."""

from typing import TYPE_CHECKING
from uuid import UUID

from django.conf import settings
from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.views.decorators.http import require_http_methods, require_POST

from apps.assistant import answers, selectors
from apps.assistant.adapters import query_embedder
from apps.assistant.lookups import (
    DIRECTION_TEXTS,
    POSSIBLE_REASON_TEXTS,
    REASON_TEXTS,
    lookup_page,
)
from apps.assistant.models import Chunk
from apps.assistant.retrieval import Source, SourceLimits
from apps.assistant.vectors import NOT_CONFIGURED, start_vectors, vector_status
from apps.reader.selectors import PageNotFound, get_page, page_tree
from apps.vault.services import rebuild_search_index
from shared.text import grouped_integer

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
        ask = self.admin_site.admin_view(require_http_methods(["GET", "POST"])(self.ask_view))
        answer = self.admin_site.admin_view(require_http_methods(["GET"])(self.answer_view))
        part = self.admin_site.admin_view(require_http_methods(["GET"])(self.answer_part_view))
        stop = self.admin_site.admin_view(require_POST(self.stop_view))
        return [
            path("search/", search, name="assistant_chunk_search"),
            path("lookup/<uuid:page_id>/", lookup, name="assistant_chunk_lookup"),
            path("vectors/", vectors, name="assistant_chunk_vectors"),
            path("reindex/", reindex, name="assistant_chunk_reindex"),
            path("ask/", ask, name="assistant_chunk_ask"),
            path("answer/<uuid:job_id>/", answer, name="assistant_chunk_answer"),
            path("answer/<uuid:job_id>/part/", part, name="assistant_chunk_answer_part"),
            path("answer/<uuid:job_id>/stop/", stop, name="assistant_chunk_answer_stop"),
        ]

    def _require_view(self, request: HttpRequest) -> None:
        if not self.has_view_permission(request):
            raise PermissionDenied

    def search_view(self, request: HttpRequest) -> HttpResponse:
        self._require_view(request)
        try:
            scope = selectors.SearchScope(request.POST.get("scope", selectors.SearchScope.ALL))
        except ValueError:
            scope = selectors.SearchScope.ALL
        counts = selectors.index_counts()
        context = self._reader_context(request)
        context.update(
            chunks=grouped_integer(counts.chunks),
            pages=grouped_integer(counts.pages),
            entries=grouped_integer(counts.entries),
            with_vector=grouped_integer(counts.with_vector),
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
                search = selectors.search_vault(query, embedder=query_embedder(), scope=scope)
                context.update(
                    q=query,
                    search=search,
                    note=selectors.note_for(search.words_only),
                    empty_message=selectors.empty_message(scope),
                    results=[(hit, _hit_url(hit)) for hit in search.results],
                )
        return TemplateResponse(request, "assistant/search.html", context)

    def lookup_view(self, request: HttpRequest, page_id: UUID) -> HttpResponse:
        self._require_view(request)
        context = self._reader_context(request)
        try:
            lookup = lookup_page(page_id)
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
            possible=[
                (row, POSSIBLE_REASON_TEXTS[row.reason].format(name=row.name))
                for row in lookup.possible
            ],
            related=[(row, DIRECTION_TEXTS[row.direction]) for row in lookup.related],
        )
        return TemplateResponse(request, "assistant/lookup.html", context)

    def vectors_view(self, request: HttpRequest) -> HttpResponse:
        self._require_view(request)
        if settings.OLLAMA_URL is None:
            self.message_user(request, NOT_CONFIGURED, level=messages.ERROR)
        else:
            start_vectors()
            self.message_user(request, "Đang tính vector ở nền. Tải lại trang để xem tiến độ.")
        return HttpResponseRedirect(reverse("admin:assistant_chunk_search"))

    def reindex_view(self, request: HttpRequest) -> HttpResponse:
        self._require_view(request)
        rebuild_search_index()
        self.message_user(
            request, "Đã cập nhật chỉ mục của truyện, phim và địa điểm. Vector được tính ở nền."
        )
        return HttpResponseRedirect(reverse("admin:assistant_chunk_search"))

    def ask_view(self, request: HttpRequest) -> HttpResponse:
        self._require_view(request)
        question = request.POST.get("question", "")
        try:
            scope = selectors.SearchScope(request.POST.get("scope", selectors.SearchScope.ALL))
        except ValueError:
            scope = selectors.SearchScope.ALL
        only_canon = bool(request.POST.get("only_canon"))
        must_have = request.POST.get("must_have", "")
        must_not_have = request.POST.get("must_not_have", "")
        page = None
        problem = None
        if request.method == "GET" and (from_key := request.GET.get("from")) is not None:
            try:
                source_job = answers.get_answer(UUID(from_key))
                if source_job.page_id is not None:
                    page, _ = get_page(source_job.page_id)
            except answers.AnswerNotFound, PageNotFound, ValueError:
                page = None
            else:
                question = source_job.question
                scope = source_job.scope
                only_canon = source_job.limits.only_canon
                must_have = _join_words(source_job.limits.must_have)
                must_not_have = _join_words(source_job.limits.must_not_have)
        elif (page_key := request.GET.get("page")) is not None:
            try:
                page, _ = get_page(UUID(page_key))
            except PageNotFound, ValueError:
                if request.method == "POST":
                    problem = _PAGE_GONE
        if request.method == "POST" and problem is None:
            limits = SourceLimits(
                only_canon=only_canon,
                must_have=(must_have,),
                must_not_have=(must_not_have,),
            )
            try:
                job = answers.start_answer(
                    question,
                    scope=scope,
                    page_id=page.pk if page else None,
                    limits=limits,
                )
            except answers.InvalidQuestion as error:
                problem = str(error)
            except answers.AnswerBusy:
                problem = answers.BUSY
            except PageNotFound:
                page, problem = None, _PAGE_GONE
            else:
                return HttpResponseRedirect(reverse("admin:assistant_chunk_answer", args=[job.id]))

        context = self._reader_context(request)
        context.update(
            question=question,
            problem=problem,
            scope=scope,
            only_canon=only_canon,
            must_have=must_have,
            must_not_have=must_not_have,
            page=page,
            folders=page.folder.split("/") if page and page.folder else [],
            recent=answers.recent_answers(),
        )
        return TemplateResponse(request, "assistant/ask.html", context)

    def _reader_context(self, request: HttpRequest) -> dict[str, object]:
        return {
            **self.admin_site.each_context(request),
            "tree": page_tree(),
            "is_nav_sidebar_enabled": False,
        }

    def answer_view(self, request: HttpRequest, job_id: UUID) -> HttpResponse:
        self._require_view(request)
        context = self._reader_context(request)
        try:
            context.update(_answer_context(answers.get_answer(job_id)))
        except answers.AnswerNotFound:
            return _gone_answer(request, context)
        return TemplateResponse(request, "assistant/answer.html", context)

    def answer_part_view(self, request: HttpRequest, job_id: UUID) -> HttpResponse:
        self._require_view(request)
        try:
            context = _answer_context(answers.get_answer(job_id))
        except answers.AnswerNotFound:
            return TemplateResponse(
                request, "assistant/answer_part.html", {"gone": answers.GONE}, status=404
            )
        return TemplateResponse(request, "assistant/answer_part.html", context)

    def stop_view(self, request: HttpRequest, job_id: UUID) -> HttpResponse:
        self._require_view(request)
        try:
            answers.stop_answer(job_id)
        except answers.AnswerNotFound:
            return _gone_answer(request, self._reader_context(request))
        return HttpResponseRedirect(reverse("admin:assistant_chunk_answer", args=[job_id]))


_PAGE_GONE = "Không có trang này nữa. Hỏi chung hoặc chọn trang khác."


def _join_words(words: tuple[str, ...]) -> str:
    spaced = ", ".join(words)
    return spaced if len(spaced) <= answers.WORDS_MAX_LENGTH else ",".join(words)


def _answer_context(job: answers.AnswerJob) -> dict[str, object]:
    parsed = job.parsed
    urls = {source.number: _hit_url(source) for source in job.sources}
    return {
        "job": job,
        "note": selectors.note_for(job.words_only),
        "parts": [
            (f"[{part}]", urls[part]) if isinstance(part, int) else (part, "")
            for part in parsed.parts
        ],
        "sources": [
            (source, urls[source.number], source.number in parsed.cited) for source in job.sources
        ],
    }


def _gone_answer(request: HttpRequest, context: dict[str, object]) -> HttpResponse:
    return TemplateResponse(
        request, "assistant/answer.html", {**context, "gone": answers.GONE}, status=404
    )


def _hit_url(hit: selectors.SearchHit | Source) -> str:
    if hit.kind == "page":
        url = reverse("admin:reader_page_read", args=[hit.id])
        return f"{url}#{hit.anchor}" if hit.anchor else url
    app_label, model_name = hit.kind.split(".", 1)
    return reverse(f"admin:{app_label}_{model_name}_change", args=[hit.id])
