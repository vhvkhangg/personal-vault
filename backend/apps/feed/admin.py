"""The PRIVATE-mode feed reader and editors."""

from __future__ import annotations

from datetime import datetime, timedelta
from typing import TYPE_CHECKING, Any, cast
from uuid import UUID

from django.contrib import admin, messages
from django.contrib.admin.views.main import PAGE_VAR, SEARCH_VAR, ChangeList
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.db.models import QuerySet
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from apps.feed import adapters, selectors, services
from apps.feed.forms import ARTICLE_FIELDS, SOURCE_FIELDS, ArticleForm, SourceForm
from apps.feed.models import NEVER_FETCHED, Article, Item, Source
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import EntryAdminMixin, TagFilter
from apps.vault.models import NameLanguage
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    SourceAdminBase = admin.ModelAdmin[Source]
    ItemAdminBase = admin.ModelAdmin[Item]
    ArticleAdminBase = admin.ModelAdmin[Article]
else:
    SourceAdminBase = ItemAdminBase = ArticleAdminBase = admin.ModelAdmin

_ITEM_SEARCH_TIMEOUT = 600


def _item_search_key(request: HttpRequest) -> str:
    return f"feed:item-search:{request_mode(request).value}:{request.user.pk}"


def _item_search(request: HttpRequest) -> str:
    if request_mode(request) is not PrivacyMode.PRIVATE:
        return ""
    return cast("str", cache.get(_item_search_key(request), ""))


def _local_datetime(value: datetime | None) -> str:
    return timezone.localtime(value).strftime("%d/%m/%Y %H:%M") if value else "—"


def _article_link(url: str, label: str, *, fallback: str | None = None) -> str:
    if not services.clean_url(url):
        return label if fallback is None else fallback
    return format_html('<a href="{}" target="_blank" rel="noopener noreferrer">{}</a>', url, label)


@admin.register(Source)
class SourceAdmin(EntryAdminMixin, SourceAdminBase):
    form = SourceForm
    list_display = ("name", "address", "checked", "result", "item_count", "star")
    list_filter = (TagFilter, "favorite")
    actions = ("fetch_selected",)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Source]:
        return selectors.list_sources(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Source | None = None) -> tuple[str, ...]:
        return (*SOURCE_FIELDS, *self.get_readonly_fields(request, obj))

    def get_readonly_fields(
        self, request: HttpRequest, obj: Source | None = None
    ) -> tuple[str, ...]:
        return ("checked", "result", "item_count") if obj is not None else ()

    def get_form(
        self, request: HttpRequest, obj: Source | None = None, change: bool = False, **kwargs: Any
    ) -> type[SourceForm]:
        form = cast("type[SourceForm]", super().get_form(request, obj, change, **kwargs))
        form.mode = request_mode(request)
        return form

    @admin.display(description="Tên")
    def name(self, obj: Source) -> str:
        return self.primary_name(obj)

    @admin.display(description="Địa chỉ RSS")
    def address(self, obj: Source) -> str:
        return obj.url if len(obj.url) <= 60 else obj.url[:60] + "…"

    @admin.display(description="Lấy lần cuối")
    def checked(self, obj: Source) -> str:
        state = getattr(obj, "fetchstate", None)
        return NEVER_FETCHED if state is None else _local_datetime(state.checked_at)

    @admin.display(description="Kết quả")
    def result(self, obj: Source) -> str:
        state = getattr(obj, "fetchstate", None)
        if state is None:
            return NEVER_FETCHED
        return services.fetch_message(
            state.outcome, status_code=state.status_code, new_count=state.new_count
        )

    @admin.display(description="Số bài")
    def item_count(self, obj: Source) -> int:
        return obj.item_count

    @admin.display(description="★", empty_value="")
    def star(self, obj: Source) -> str:
        return "★" if obj.favorite else ""

    @admin.action(description="Lấy bài mới", permissions=["change"])
    def fetch_selected(self, request: HttpRequest, queryset: QuerySet[Source]) -> None:
        ids = list(queryset.values_list("pk", flat=True))
        if ids:
            _fetch(self, request, ids)

    def save_model(self, request: HttpRequest, obj: Source, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        address_changed = data["url"] != form.initial.get("url")
        if change:
            saved = services.update_source(obj.pk, mode=mode, now=now, changes={"url": data["url"]})
            self.save_entry_extras(request, saved, form)
            self.save_sensitivity(request, saved, form)
        else:
            saved = services.create_source(
                mode=mode, now=now, names=[vault.NewName(data["name"], NameLanguage.VI)],
                url=data["url"], nsfw=data["nsfw"],
                sensitivity_override=data["sensitivity_override"] or None,
            )  # fmt: skip
            self.save_entry_extras(request, saved, form)
        obj.pk = obj.id = saved.pk
        if not change or address_changed:
            # Commit the source and release SQLite's write lock before reaching its site.
            transaction.on_commit(lambda: self._fetch_saved(request, saved.pk))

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


@admin.register(Item)
class ItemAdmin(ItemAdminBase):
    change_list_template = "feed/item_change_list.html"
    fields = ("title", "source", "summary", "url", "published_at")
    list_display = ("article_title", "source_name", "snippet", "published", "saved_mark")
    list_display_links = None
    list_filter = (SourceFilter, PublishedFilter)
    list_per_page = 100
    actions = ("save_selected",)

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

    @admin.display(description="Tiêu đề")
    def article_title(self, obj: Item) -> str:
        return _article_link(obj.url, obj.title)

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

    def has_save_permission(self, request: HttpRequest) -> bool:
        return self.has_view_permission(request) and request.user.has_perm("feed.add_article")

    @admin.action(description="Lưu bài", permissions=["save"])
    def save_selected(self, request: HttpRequest, queryset: QuerySet[Item]) -> None:
        ids = list(queryset.values_list("pk", flat=True))
        result = services.save_items(ids, mode=request_mode(request), now=vault.clock.now())
        self.message_user(request, result.message(), level=messages.SUCCESS)

    def _can_fetch(self, request: HttpRequest) -> bool:
        return (
            request_mode(request) is PrivacyMode.PRIVATE
            and self.has_view_permission(request)
            and request.user.has_perm("feed.change_source")
        )

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        searching = request.method == "POST" and "_feed_search" in request.POST
        if searching or SEARCH_VAR in request.GET:
            if request_mode(request) is not PrivacyMode.PRIVATE or not self.has_view_permission(
                request
            ):
                raise PermissionDenied
            params = request.GET.copy()
            params.pop(SEARCH_VAR, None)
            params.pop(PAGE_VAR, None)
            if searching:
                cache.set(
                    _item_search_key(request), request.POST.get("search", "").strip(),
                    timeout=_ITEM_SEARCH_TIMEOUT,
                )  # fmt: skip
            query = params.urlencode()
            return HttpResponseRedirect(f"{request.path}?{query}" if query else request.path)
        return super().changelist_view(
            request, {
                **(extra_context or {}), "can_fetch": self._can_fetch(request),
                "feed_search": _item_search(request),
            },
        )  # fmt: skip

    def get_urls(self) -> list[URLPattern]:
        fetch_all = self.admin_site.admin_view(require_POST(self.fetch_all_view))
        return [path("fetch-all/", fetch_all, name="feed_item_fetch_all"), *super().get_urls()]

    def fetch_all_view(self, request: HttpRequest) -> HttpResponse:
        if not self._can_fetch(request):
            raise PermissionDenied
        _fetch(self, request, [])
        cache.delete(_item_search_key(request))
        return HttpResponseRedirect(reverse("admin:feed_item_changelist"))


@admin.register(Article)
class ArticleAdmin(EntryAdminMixin, ArticleAdminBase):
    form = ArticleForm
    fields = ARTICLE_FIELDS
    list_display = (
        "title",
        "website",
        "open_article",
        "published",
        "tag_names",
        "star",
        "saved_at",
    )
    list_filter = (TagFilter, "favorite")

    def get_queryset(self, request: HttpRequest) -> QuerySet[Article]:
        return selectors.list_articles(mode=request_mode(request))

    def get_form(
        self, request: HttpRequest, obj: Article | None = None, change: bool = False, **kwargs: Any
    ) -> type[ArticleForm]:
        form = cast("type[ArticleForm]", super().get_form(request, obj, change, **kwargs))
        form.mode = request_mode(request)
        return form

    def get_changelist_instance(self, request: HttpRequest) -> ChangeList:
        page = super().get_changelist_instance(request)
        articles: QuerySet[Article] = page.result_list
        tags = vault_reads.tags_by_entry(articles, mode=request_mode(request))
        for article in articles:
            article.pv_tag_names = ", ".join(tags.get(article.pk, []))
        return page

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

    @admin.display(description="Tag")
    def tag_names(self, obj: Article) -> str:
        names: str = getattr(obj, "pv_tag_names", "")
        return names

    @admin.display(description="★", empty_value="")
    def star(self, obj: Article) -> str:
        return "★" if obj.favorite else ""

    @admin.display(description="Lưu lúc")
    def saved_at(self, obj: Article) -> str:
        return _local_datetime(obj.created_at)

    def save_model(self, request: HttpRequest, obj: Article, form: Any, change: bool) -> None:
        data, mode, now = form.cleaned_data, request_mode(request), vault.clock.now()
        if change:
            saved = services.update_article(
                obj.pk, mode=mode, now=now,
                changes={"url": data["url"], "summary": data["summary"],
                         "published_at": data["published_at"]},
            )  # fmt: skip
            self.save_entry_extras(request, saved, form)
            self.save_sensitivity(request, saved, form)
        else:
            saved = services.create_article(
                mode=mode, now=now, names=[vault.NewName(data["name"], NameLanguage.VI)],
                url=data["url"], summary=data["summary"], published_at=data["published_at"],
                nsfw=data["nsfw"], sensitivity_override=data["sensitivity_override"] or None,
            )  # fmt: skip
            self.save_entry_extras(request, saved, form)
        obj.pk = obj.id = saved.pk
