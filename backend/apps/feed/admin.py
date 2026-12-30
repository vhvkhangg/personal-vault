"""The feed reader and editors."""

from __future__ import annotations

from collections.abc import Iterator
from datetime import datetime, timedelta
from itertools import batched, islice
from typing import TYPE_CHECKING, Any, cast
from urllib.parse import urlsplit
from uuid import UUID

from django.contrib import admin, messages
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.admin.options import IncorrectLookupParameters
from django.contrib.admin.views.main import PAGE_VAR, SEARCH_VAR, ChangeList
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import Q, QuerySet, TextChoices
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseBadRequest,
    HttpResponseRedirect,
)
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from apps.feed import adapters, selectors, services
from apps.feed.forms import ARTICLE_FIELDS, SOURCE_FIELDS, ArticleForm, SourceForm
from apps.feed.models import MARK_MAX, NEVER_FETCHED, Article, Item, Source
from apps.media import services as media
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import EntryAdminMixin, TagFilter, check_page_mode
from apps.vault.models import Entry, NameLanguage
from shared.admin_names import RecordNameMixin
from shared.clock import local_text
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    from django.contrib.admin.filters import _ListFilterChoices

    SourceAdminBase = admin.ModelAdmin[Source]
    ItemAdminBase = admin.ModelAdmin[Item]
    ArticleAdminBase = admin.ModelAdmin[Article]
else:
    SourceAdminBase = ItemAdminBase = ArticleAdminBase = admin.ModelAdmin

_ITEM_SEARCH_TIMEOUT = 600
_ITEM_SEARCH_ATTR = "feed_item_search"
_PAGE_SEARCH = "page_search"
PICTURE_ATTR = "pv_article_picture"  # the small one of the list
PICTURES_ATTR = "pv_article_pictures"  # the box of the page
# On the one page whose pictures the browser takes from the sites themselves.
PICTURE_GUARDS = {
    # The address was checked, but the site may redirect, or its name lead, to the router or
    # another device here. Those have no valid certificate, and the browser applies this rule
    # again at every redirect.
    "Content-Security-Policy": "img-src 'self' data: https:",
    # The browser sends no cookie with a picture: the site must not learn which of its readers
    # the owner is.
    "Cross-Origin-Embedder-Policy": "credentialless",
}


def _item_search_key(request: HttpRequest) -> str:
    return f"feed:item-search:{request_mode(request).value}:{request.user.pk}"


def _item_search(request: HttpRequest) -> str:
    """The search in force, the same for the whole request. A form of the page brings the text
    it was drawn with: the kept one ends after 10 minutes or changes in another tab, and the
    form would then act on articles nobody saw."""
    text = getattr(request, _ITEM_SEARCH_ATTR, None)
    if text is None:
        text = request.POST.get(_PAGE_SEARCH)
        if text is None:
            text = cache.get(_item_search_key(request), "")
        setattr(request, _ITEM_SEARCH_ATTR, text)
    return cast("str", text)


def _keep_item_search(request: HttpRequest, text: str) -> None:
    cache.set(_item_search_key(request), text, timeout=_ITEM_SEARCH_TIMEOUT)


def _local_datetime(value: datetime | None) -> str:
    return local_text(value, zone=timezone.get_current_timezone())


def _article_link(url: str, label: str, *, fallback: str | None = None) -> str:
    if not services.clean_url(url):
        return label if fallback is None else fallback
    return format_html('<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>', url, label)


def _over_https(url: str) -> str:
    """The address the list asks for, which `PICTURE_GUARDS` lets through; "" for an `http` one
    with a port, where no `https` answers."""
    parts = urlsplit(url)
    if parts.scheme != "http":
        return url
    return "" if parts.port is not None else f"https{url[len(parts.scheme) :]}"


@admin.register(Source)
class SourceAdmin(EntryAdminMixin, SourceAdminBase):
    form = SourceForm
    list_display = ("name", "address", "checked", "result", "item_count", "star")
    list_filter = (TagFilter, "favorite")
    actions = ("delete_selected", "fetch_selected")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Source]:
        return selectors.list_sources(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Source | None = None) -> tuple[str, ...]:
        return (*SOURCE_FIELDS, *self.get_readonly_fields(request, obj))

    def get_readonly_fields(
        self, request: HttpRequest, obj: Source | None = None
    ) -> tuple[str, ...]:
        return ("checked", "result", "item_count") if obj is not None else ()

    @admin.display(description="Tên")
    def name(self, obj: Source) -> str:
        return self.primary_name(obj)

    @admin.display(description="Địa chỉ RSS")
    def address(self, obj: Source) -> str:
        return obj.url if len(obj.url) <= 60 else obj.url[:60] + "…"

    @admin.display(description="Lấy lần cuối")
    def checked(self, obj: Source) -> str:
        state = selectors.current_fetch_state(obj)
        return NEVER_FETCHED if state is None else _local_datetime(state.checked_at)

    @admin.display(description="Kết quả")
    def result(self, obj: Source) -> str:
        state = selectors.current_fetch_state(obj)
        if state is None:
            return NEVER_FETCHED
        return services.fetch_message(
            state.outcome, status_code=state.status_code, new_count=state.new_count
        )

    @admin.display(description="Số bài")
    def item_count(self, obj: Source) -> str:
        return f"{obj.unread_count} chưa đọc / {obj.item_count}"

    @admin.action(description="Lấy bài mới", permissions=["change"])
    def fetch_selected(self, request: HttpRequest, queryset: QuerySet[Source]) -> None:
        ids = list(queryset.values_list("pk", flat=True))
        if ids:
            _fetch(self, request, ids)

    def save_model(self, request: HttpRequest, obj: Source, form: Any, change: bool) -> None:
        super().save_model(request, obj, form, change)
        if not change or form.cleaned_data["url"] != form.initial.get("url"):
            # Commit before reaching the site, once all entry fields are saved.
            transaction.on_commit(lambda: self._fetch_saved(request, obj.pk))

    def update_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Source:
        data = form.cleaned_data
        return services.update_source(
            obj.pk, mode=mode, now=vault.clock.now(), changes={"url": data["url"]}
        )

    def create_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Source:
        data = form.cleaned_data
        return services.create_source(
            mode=mode,
            now=vault.clock.now(),
            names=[vault.NewName(data["name"], NameLanguage.VI)],
            url=data["url"],
        )

    def _fetch_saved(self, request: HttpRequest, source_id: UUID) -> None:
        try:
            run = services.fetch_sources(
                [source_id], mode=request_mode(request), now=vault.clock.now(),
                fetcher=adapters.feed_fetcher(),
            )  # fmt: skip
        except vault_reads.EntryNotFound:
            return
        for result in run.results:
            text = result.message()
            if not result.failed:
                text += "."
            self.message_user(
                request,
                f"{result.source_name}: {text}",
                level=messages.WARNING if result.failed else messages.SUCCESS,
            )


def _fetch(model_admin: admin.ModelAdmin[Any], request: HttpRequest, ids: list[UUID]) -> None:
    run = services.fetch_sources(
        ids, mode=request_mode(request), now=vault.clock.now(), fetcher=adapters.feed_fetcher()
    )
    level = messages.WARNING if any(result.failed for result in run.results) else messages.SUCCESS
    model_admin.message_user(request, run.summary_text(), level=level)


class ReadChoice(TextChoices):
    UNREAD = "chua", "Chưa đọc"
    READ = "roi", "Đã đọc"
    ALL = "tat-ca", "Tất cả"


class ReadFilter(admin.SimpleListFilter):
    title = "đã đọc"
    parameter_name = "da-doc"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [(choice.value, choice.label) for choice in ReadChoice]

    def value(self) -> str | None:
        """The choice in force: without one, what is unread; a search looks through all."""
        given = super().value()
        if given is not None:
            return given
        return ReadChoice.ALL if _item_search(self.request) else ReadChoice.UNREAD

    def choices(self, changelist: ChangeList) -> Iterator[_ListFilterChoices]:
        return islice(super().choices(changelist), 1, None)  # without Django's own "All"

    def queryset(self, request: HttpRequest, queryset: QuerySet[Item]) -> QuerySet[Item]:
        value = self.value()
        if value == ReadChoice.ALL:
            return queryset
        if value not in (ReadChoice.UNREAD, ReadChoice.READ):
            return queryset.none()
        # Opening an article marks it while its row stays on the page: ticked there, it is
        # still meant ("Lưu bài" after reading it).
        ticked = request.POST.getlist(ACTION_CHECKBOX_NAME)
        return queryset.filter(Q(read_at__isnull=value == ReadChoice.UNREAD) | Q(pk__in=ticked))


class SourceFilter(admin.SimpleListFilter):
    title = "nguồn"
    parameter_name = "nguon"

    def lookups(self, request: HttpRequest, model_admin: Any) -> list[tuple[str, str]]:
        return [
            (str(feed.pk), getattr(feed, vault_reads.PRIMARY_NAME, None) or "—")
            for feed in selectors.list_sources(mode=request_mode(request))
        ]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Item]) -> QuerySet[Item]:
        value = self.value()
        if value is None:
            return queryset
        try:
            return queryset.filter(source_id=UUID(value))
        except ValueError:
            return queryset.none()


class PublishedFilter(admin.SimpleListFilter):
    title = "ngày đăng"
    parameter_name = "ngay-dang"

    def lookups(self, request: HttpRequest, model_admin: Any) -> tuple[tuple[str, str], ...]:
        return (("today", "Hôm nay"), ("week", "7 ngày qua"), ("month", "Tháng này"))

    def queryset(self, request: HttpRequest, queryset: QuerySet[Item]) -> QuerySet[Item]:
        today = timezone.localdate(vault.clock.now())
        tomorrow = today + timedelta(days=1)
        match self.value():
            case "today":
                start, until = today, tomorrow
            case "week":
                start, until = today - timedelta(days=6), tomorrow
            case "month":
                start = today.replace(day=1)
                until = (start + timedelta(days=32)).replace(day=1)
            case _:
                return queryset
        return queryset.filter(sort_at__date__gte=start, sort_at__date__lt=until)


class ItemChangeList(ChangeList):
    newest_unread: UUID | None
    all_read: bool

    def get_results(self, request: HttpRequest) -> None:
        try:
            super().get_results(request)
        except IncorrectLookupParameters:
            # Reading shortens the list, so the page asked for may be gone; Django would drop
            # the filters and an action sent from that page.
            self.page_num = 1
            super().get_results(request)
        # Asked before the rows are read: an article that comes in between is not marked.
        unread = self.queryset.filter(read_at__isnull=True)
        self.newest_unread = unread.order_by("-pk").values_list("pk", flat=True).first()
        # An empty list means so only when nothing but the choice "Chưa đọc" narrows it.
        choice = self.params.get(ReadFilter.parameter_name, ReadChoice.UNREAD)
        self.all_read = (
            self.result_count == 0
            and choice == ReadChoice.UNREAD
            and not _item_search(request)
            and set(self.get_filters_params()) <= {ReadFilter.parameter_name}
        )


@admin.register(Item)
class ItemAdmin(RecordNameMixin, ItemAdminBase):
    change_list_template = "feed/item_change_list.html"
    readonly_fields = ("source_name",)
    fields = ("title", "source_name", "summary", "url", "published_at")
    list_display = (
        "picture",
        "article_title",
        "source_name",
        "snippet",
        "published",
        "saved_mark",
        "read_mark",
    )
    list_display_links = None
    list_filter = (ReadFilter, SourceFilter, PublishedFilter)
    list_per_page = 100
    actions = ("save_selected", "mark_read", "mark_unread")

    class Media:
        js = ("feed/read.js",)

    def get_changelist(self, request: HttpRequest, **kwargs: Any) -> type[ChangeList]:
        return ItemChangeList

    def get_queryset(self, request: HttpRequest) -> QuerySet[Item]:
        return selectors.list_items(mode=request_mode(request))

    def get_search_results(
        self, request: HttpRequest, queryset: QuerySet[Item], search_term: str
    ) -> tuple[QuerySet[Item], bool]:
        items = selectors.search_items(queryset, _item_search(request), mode=request_mode(request))
        return items, False

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Item | None = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Item | None = None) -> bool:
        return False

    @admin.display(description="Ảnh", empty_value="")
    def picture(self, obj: Item) -> str:
        """The browser asks the site for it, only once it is on screen and without saying which
        page it stands on. `feed/read.js` hides one that does not load."""
        url = _over_https(services.public_image_url(obj.image_url))
        if not url:
            return ""
        return format_html(
            '<img loading="lazy" referrerpolicy="no-referrer" alt="" width="80" src="{}">', url
        )

    @admin.display(description="Tiêu đề")
    def article_title(self, obj: Item) -> str:
        return _article_link(obj.url, obj.title)

    def record_name(self, obj: Item) -> str:
        return obj.title

    @admin.display(description="Nguồn")
    def source_name(self, obj: Item) -> str:
        return obj.source_name or "—"

    @admin.display(description="Tóm tắt", empty_value="")
    def snippet(self, obj: Item) -> str:
        return obj.summary[:120]

    @admin.display(description="Ngày đăng")
    def published(self, obj: Item) -> str:
        return _local_datetime(obj.published_at)

    @admin.display(description="Đã lưu", empty_value="")
    def saved_mark(self, obj: Item) -> str:
        return "✓" if obj.saved else ""

    @admin.display(description="Đã đọc", empty_value="")
    def read_mark(self, obj: Item) -> str:
        return "✓" if obj.read_at is not None else ""

    def has_save_permission(self, request: HttpRequest) -> bool:
        return self.has_view_permission(request) and request.user.has_perm("feed.add_article")

    @admin.action(description="Lưu bài", permissions=["save"])
    def save_selected(self, request: HttpRequest, queryset: QuerySet[Item]) -> None:
        ids = list(queryset.values_list("pk", flat=True))
        mode, now = request_mode(request), vault.clock.now()
        result = services.save_pictures(
            services.save_items(ids, mode=mode, now=now),
            mode=mode, now=now, fetcher=adapters.picture_fetcher(),
        )  # fmt: skip
        self.message_user(request, result.message(), level=messages.SUCCESS)

    @admin.action(description="Đánh dấu đã đọc", permissions=["view"])
    def mark_read(self, request: HttpRequest, queryset: QuerySet[Item]) -> None:
        self._say_marked(request, self._mark(request, queryset, read=True), "đã đọc")

    @admin.action(description="Đánh dấu chưa đọc", permissions=["view"])
    def mark_unread(self, request: HttpRequest, queryset: QuerySet[Item]) -> None:
        self._say_marked(request, self._mark(request, queryset, read=False), "chưa đọc")

    def _mark(self, request: HttpRequest, queryset: QuerySet[Item], *, read: bool) -> int:
        ids = list(queryset.values_list("pk", flat=True))
        mode, now = request_mode(request), vault.clock.now()
        with transaction.atomic():
            return sum(
                services.mark_items(batch, mode=mode, read=read, now=now)
                for batch in batched(ids, MARK_MAX, strict=False)
            )

    def _say_marked(self, request: HttpRequest, count: int, state: str) -> None:
        if count:
            text, level = f"Đã đánh dấu {count} bài là {state}.", messages.SUCCESS
        else:
            text, level = "Không có bài nào cần đánh dấu.", messages.INFO
        self.message_user(request, text, level=level)

    def _can_fetch(self, request: HttpRequest) -> bool:
        return self.has_view_permission(request) and request.user.has_perm("feed.change_source")

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        searching = request.method == "POST" and "_feed_search" in request.POST
        if searching or SEARCH_VAR in request.GET:
            if not self.has_view_permission(request):
                raise PermissionDenied
            params = request.GET.copy()
            params.pop(SEARCH_VAR, None)
            params.pop(PAGE_VAR, None)
            if searching:
                _keep_item_search(request, request.POST.get("search", "").strip())
            query = params.urlencode()
            return HttpResponseRedirect(f"{request.path}?{query}" if query else request.path)
        response = super().changelist_view(
            request, {
                **(extra_context or {}), "can_fetch": self._can_fetch(request),
                "feed_search": _item_search(request),
            },
        )  # fmt: skip
        for name, value in PICTURE_GUARDS.items():
            response.headers[name] = value
        return response

    def get_urls(self) -> list[URLPattern]:
        fetch_all = self.admin_site.admin_view(require_POST(self.fetch_all_view))
        mark_read = self.admin_site.admin_view(require_POST(self.mark_read_view))
        return [
            path("fetch-all/", fetch_all, name="feed_item_fetch_all"),
            path("mark-read/", mark_read, name="feed_item_mark_read"),
            *super().get_urls(),
        ]

    def mark_read_view(self, request: HttpRequest) -> HttpResponse:
        """Mark the list of the page this button stands on, its filters in the address."""
        if not self.has_view_permission(request):
            raise PermissionDenied
        params = request.GET.copy()
        params.pop(SEARCH_VAR, None)
        query = params.urlencode()
        page = reverse("admin:feed_item_changelist") + (f"?{query}" if query else "")
        # A search typed with the PIN open must not be kept, and shown, after it is closed.
        refused = check_page_mode(request, back_to=page)
        if refused is not None:
            return refused
        try:
            newest = UUID(request.POST.get("newest", ""))
        except ValueError:
            return HttpResponseBadRequest()
        try:
            items = self.get_changelist_instance(request).queryset
        except IncorrectLookupParameters:
            return HttpResponseRedirect(page)  # the list itself answers for a wrong filter
        count = services.mark_all_read(items, newest=newest, now=vault.clock.now())
        self._say_marked(request, count, "đã đọc")
        _keep_item_search(request, _item_search(request))  # it may have ended meanwhile
        return HttpResponseRedirect(page)

    def fetch_all_view(self, request: HttpRequest) -> HttpResponse:
        if not self._can_fetch(request):
            raise PermissionDenied
        _fetch(self, request, [])
        cache.delete(_item_search_key(request))
        return HttpResponseRedirect(reverse("admin:feed_item_changelist"))


@admin.register(Article)
class ArticleAdmin(EntryAdminMixin, ArticleAdminBase):
    form = ArticleForm
    readonly_fields = ("pictures",)
    list_display = (
        "picture",
        "title",
        "website",
        "open_article",
        "published",
        "tag_names",
        "star",
        "saved_at",
    )
    list_display_links = ("title",)
    list_filter = (TagFilter, "favorite")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Article]:
        return selectors.list_articles(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Article | None = None) -> tuple[str, ...]:
        return ARTICLE_FIELDS if obj is None else (*ARTICLE_FIELDS, "pictures")

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        page = super().get_changelist_instance(request)
        rows: QuerySet[Article] = page.result_list
        pictures = media.main_pictures([row.pk for row in rows], mode=request_mode(request))
        for row in rows:
            setattr(row, PICTURE_ATTR, pictures.get(row.pk, ""))
        return page

    def render_change_form(
        self, request: HttpRequest, context: dict[str, Any], add: bool = False,
        change: bool = False, form_url: str = "", obj: Article | None = None,
    ) -> Any:  # fmt: skip
        if obj is not None:
            # The field below gets the article and not the request, so the article carries its box.
            setattr(obj, PICTURES_ATTR, media.picture_box(obj.pk, mode=request_mode(request)))
        return super().render_change_form(request, context, add, change, form_url, obj)

    @admin.display(description="Ảnh", empty_value="")
    def picture(self, obj: Article) -> str:
        return str(getattr(obj, PICTURE_ATTR, ""))

    @admin.display(description="Ảnh")
    def pictures(self, obj: Article) -> str:
        return str(getattr(obj, PICTURES_ATTR))

    @admin.display(description="Tiêu đề")
    def title(self, obj: Article) -> str:
        return self.primary_name(obj)

    @admin.display(description="Trang")
    def website(self, obj: Article) -> str:
        return obj.site

    @admin.display(description="Mở")
    def open_article(self, obj: Article) -> str:
        return _article_link(obj.url, "Mở bài", fallback="—")

    @admin.display(description="Ngày đăng")
    def published(self, obj: Article) -> str:
        return _local_datetime(obj.published_at)

    @admin.display(description="Lưu lúc")
    def saved_at(self, obj: Article) -> str:
        return _local_datetime(obj.created_at)

    def update_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Article:
        data = form.cleaned_data
        return services.update_article(
            obj.pk,
            mode=mode,
            now=vault.clock.now(),
            changes={
                "url": data["url"],
                "summary": data["summary"],
                "published_at": data["published_at"],
            },
        )

    def create_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Article:
        data = form.cleaned_data
        return services.create_article(
            mode=mode,
            now=vault.clock.now(),
            names=[vault.NewName(data["name"], NameLanguage.VI)],
            url=data["url"],
            summary=data["summary"],
            published_at=data["published_at"],
        )
