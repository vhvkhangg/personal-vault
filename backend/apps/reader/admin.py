"""The PRIVATE-mode controls for the read-only Obsidian index."""

from __future__ import annotations

from collections.abc import Iterator
from hashlib import sha256
from json import dumps
from typing import TYPE_CHECKING, Any, TypedDict

from django.conf import settings
from django.contrib import admin
from django.contrib.admin.views.main import ChangeList
from django.core.cache import cache
from django.core.exceptions import PermissionDenied
from django.db.models import Count, OuterRef, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.http import HttpRequest, HttpResponse, HttpResponseRedirect
from django.template.defaultfilters import filesizeformat
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.utils.html import format_html
from django.views.decorators.http import require_POST

from apps.reader import services, sources
from apps.reader.models import BROKEN_LINK_STATUSES, LinkStatus, Page, PageHeading, PageLink
from shared.clock import SystemClock
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    from django.contrib.admin.filters import _ListFilterChoices
    from django_stubs_ext import WithAnnotations

    class _Counts(TypedDict):
        heading_count: int
        outgoing_count: int
        incoming_count: int

    IndexedPage = WithAnnotations[Page, _Counts]
    PageAdminBase = admin.ModelAdmin[Page]
    PageLinkAdminBase = admin.ModelAdmin[PageLink]
else:
    PageAdminBase = PageLinkAdminBase = admin.ModelAdmin

_clock = SystemClock()
_SCAN_NOTICE_TIMEOUT = 600


class _ReadOnly:
    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


class ProblemFilter(admin.SimpleListFilter):
    title = "Vấn đề"
    parameter_name = "van-de"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> tuple[tuple[str, str], ...]:
        return (("yes", "Có"), ("no", "Không"))

    def queryset(self, request: HttpRequest, queryset: QuerySet[Page]) -> QuerySet[Page]:
        if self.value() == "yes":
            return queryset.exclude(problems=[])
        if self.value() == "no":
            return queryset.filter(problems=[])
        return queryset


class StatusFilter(admin.SimpleListFilter):
    title = "Trạng thái"
    parameter_name = "trang-thai"

    def lookups(
        self, request: HttpRequest, model_admin: admin.ModelAdmin[Any]
    ) -> tuple[tuple[str, str], ...]:
        return (
            ("broken", "Hỏng"),
            (LinkStatus.AMBIGUOUS, LinkStatus.AMBIGUOUS.label),
            (LinkStatus.OTHER_FILE, LinkStatus.OTHER_FILE.label),
            (LinkStatus.OK, LinkStatus.OK.label),
            ("all", "Tất cả"),
        )

    def queryset(self, request: HttpRequest, queryset: QuerySet[PageLink]) -> QuerySet[PageLink]:
        value = self.value()
        if value == "all":
            return queryset
        if value in (LinkStatus.AMBIGUOUS, LinkStatus.OTHER_FILE, LinkStatus.OK):
            return queryset.filter(status=value)
        return queryset.filter(status__in=BROKEN_LINK_STATUSES)

    def choices(self, changelist: ChangeList) -> Iterator[_ListFilterChoices]:
        value = self.value() or "broken"
        for key, label in self.lookup_choices:
            yield {
                "selected": value == key,
                "query_string": changelist.get_query_string({self.parameter_name: key}),
                "display": label,
            }


def _count_related(queryset: QuerySet[Any], relation: str) -> Coalesce:
    counts = queryset.filter(**{relation: OuterRef("pk")}).order_by().values(relation)
    return Coalesce(Subquery(counts.annotate(total=Count("pk")).values("total")), 0)


def _page_link(page: Page | None) -> str:
    if page is None:
        return ""
    return format_html(
        '<a href="{}">{}</a>', reverse("admin:reader_page_change", args=[page.pk]), page.title
    )


def _value_text(value: Any) -> str:
    return value if isinstance(value, str) else dumps(value, ensure_ascii=False)


def _scan_notice_key(request: HttpRequest) -> str | None:
    session_cookie = request.COOKIES.get(settings.SESSION_COOKIE_NAME)
    if not session_cookie:
        return None
    scope = sha256(session_cookie.encode()).hexdigest()
    return f"reader:scan-notice:{request.user.pk}:{scope}"


@admin.register(Page)
class PageAdmin(_ReadOnly, PageAdminBase):
    change_list_template = "reader/page_list.html"
    change_form_template = "reader/page_detail.html"
    list_display = (
        "title",
        "folder",
        "headings_count",
        "outgoing_count",
        "incoming_count",
        "first_problem",
        "modified",
    )
    ordering = ("position",)
    list_per_page = 500
    list_max_show_all = 500
    list_filter = (ProblemFilter,)
    fields = readonly_fields = (
        "path",
        "source_label",
        "modified",
        "size_label",
        "frontmatter_text",
        "problem_text",
    )

    def get_queryset(self, request: HttpRequest) -> QuerySet[Page]:
        # Independent counts avoid multiplying rows from the three reverse relations.
        return (
            super()
            .get_queryset(request)
            .annotate(
                heading_count=_count_related(PageHeading.objects.all(), "page_id"),
                outgoing_count=_count_related(PageLink.objects.all(), "page_id"),
                incoming_count=_count_related(PageLink.objects.all(), "target_page_id"),
            )
        )

    @admin.display(description="Heading")
    def headings_count(self, page: IndexedPage) -> int:
        return page.heading_count

    @admin.display(description="Liên kết ra")
    def outgoing_count(self, page: IndexedPage) -> int:
        return page.outgoing_count

    @admin.display(description="Liên kết tới")
    def incoming_count(self, page: IndexedPage) -> int:
        return page.incoming_count

    @admin.display(description="Vấn đề", empty_value="")
    def first_problem(self, page: Page) -> str:
        return str(page.problems[0]) if page.problems else ""

    @admin.display(description="Sửa lần cuối")
    def modified(self, page: Page) -> str:
        return timezone.localtime(page.modified_at).strftime("%d/%m/%Y %H:%M")

    @admin.display(description="Nguồn")
    def source_label(self, page: Page) -> str:
        source = sources.ideaverse()
        return source.label if page.source == source.key else page.source

    @admin.display(description="Cỡ")
    def size_label(self, page: Page) -> str:
        return filesizeformat(page.size)

    @admin.display(description="Frontmatter", empty_value="")
    def frontmatter_text(self, page: Page) -> str:
        return "\n".join(
            f"{key}: "
            + (
                ", ".join(map(_value_text, value))
                if isinstance(value, list)
                else _value_text(value)
            )
            for key, value in page.frontmatter.items()
        )

    @admin.display(description="Vấn đề", empty_value="")
    def problem_text(self, page: Page) -> str:
        return "\n".join(page.problems)

    def render_change_form(
        self,
        request: HttpRequest,
        context: dict[str, Any],
        add: bool = False,
        change: bool = False,
        form_url: str = "",
        obj: Page | None = None,
    ) -> HttpResponse:
        if obj is not None:
            context.update(
                headings=obj.headings.order_by("order"),
                outgoing=obj.outgoing_links.select_related("target_page").order_by("order"),
                incoming=obj.incoming_links.select_related("page").order_by(
                    "page__position", "line", "order"
                ),
            )
        return super().render_change_form(request, context, add, change, form_url, obj)

    def changelist_view(
        self, request: HttpRequest, extra_context: dict[str, Any] | None = None
    ) -> HttpResponse:
        if (
            request_mode(request) is PrivacyMode.PRIVATE
            and self.has_view_permission(request)
            and (key := _scan_notice_key(request)) is not None
        ):
            notice = cache.get(key)
            if notice is not None:
                cache.delete(key)
                extra_context = {**(extra_context or {}), "scan_notice": notice}
        return super().changelist_view(request, extra_context)

    def get_urls(self) -> list[URLPattern]:
        scan = self.admin_site.admin_view(require_POST(self.scan_view))
        return [path("scan/", scan, name="reader_page_scan"), *super().get_urls()]

    def scan_view(self, request: HttpRequest) -> HttpResponse:
        if request_mode(request) is not PrivacyMode.PRIVATE or not self.has_view_permission(
            request
        ):
            raise PermissionDenied
        source = sources.ideaverse()
        try:
            result = services.scan_source(source, now=_clock.now())
        except services.ReaderError as error:
            notice = {"level": "error", "text": error.message}
        else:
            notice = {"level": "success", "text": result.message(source.label)}
        # Keep feedback off the PIN page, which also renders Django's global messages.
        if (key := _scan_notice_key(request)) is not None:
            cache.set(key, notice, timeout=_SCAN_NOTICE_TIMEOUT)
        return HttpResponseRedirect(reverse("admin:reader_page_changelist"))


@admin.register(PageLink)
class PageLinkAdmin(_ReadOnly, PageLinkAdminBase):
    list_display = fields = readonly_fields = (
        "from_page",
        "line",
        "link_label",
        "status",
        "to_page",
    )
    list_display_links = None
    list_filter = (StatusFilter,)
    list_select_related = ("page", "target_page")
    ordering = ("page__position", "line", "order")

    @admin.display(description="Từ trang")
    def from_page(self, link: PageLink) -> str:
        return _page_link(link.page)

    @admin.display(description="Liên kết")
    def link_label(self, link: PageLink) -> str:
        return link.label

    @admin.display(description="Tới trang", empty_value="")
    def to_page(self, link: PageLink) -> str:
        return _page_link(link.target_page)
