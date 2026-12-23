"""Read the local index. No mode here: a page is never NSFW (docs/privacy.md)."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from django.db.models import Count, F, OuterRef, Q, QuerySet, Subquery

from apps.reader import sources
from apps.reader.models import LinkStatus as LinkStatus
from apps.reader.models import Page, PageHeading, PageLink
from shared.text import vietnamese_sort_key


class PageNotFound(Exception):
    pass


@dataclass(frozen=True)
class PageNode:
    id: UUID
    title: str


@dataclass(frozen=True)
class FolderNode:
    name: str
    folders: list[FolderNode]
    pages: list[PageNode]


@dataclass(frozen=True)
class SourceTree:
    key: str
    label: str
    folders: list[FolderNode]
    pages: list[PageNode]


@dataclass(frozen=True)
class Backlink:
    page_id: UUID
    title: str
    folder: str
    count: int


class LinkDirection(StrEnum):
    OUT = "out"
    IN = "in"
    BOTH = "both"


@dataclass(frozen=True)
class RelatedPage:
    page_id: UUID
    title: str
    location: str
    direction: LinkDirection


@dataclass(frozen=True)
class LinkSection:
    heading: int | None
    status: LinkStatus


@dataclass
class _Tree:
    folders: dict[str, _Tree] = field(default_factory=dict)
    pages: list[PageNode] = field(default_factory=list)

    def add(self, folder: str, node: PageNode) -> None:
        branch = self
        if folder:
            for name in folder.split("/"):
                if name not in branch.folders:
                    branch.folders[name] = _Tree()
                branch = branch.folders[name]
        branch.pages.append(node)

    def ordered_folders(self) -> list[FolderNode]:
        return [
            FolderNode(name, folder.ordered_folders(), folder.pages)
            for name, folder in sorted(
                self.folders.items(), key=lambda item: vietnamese_sort_key(item[0])
            )
        ]


def all_pages() -> QuerySet[Page]:
    """Every page, also of a source no longer configured, until a scan drops it."""
    return Page.objects.all()


def get_page(page_id: UUID) -> tuple[Page, tuple[PageHeading, ...]]:
    try:
        page = all_pages().get(pk=page_id)
    except Page.DoesNotExist:
        raise PageNotFound from None
    return page, tuple(page.headings.order_by("order"))


def page_tree() -> list[SourceTree]:
    trees: dict[str, _Tree] = {}
    for key, folder, page_id, title in (
        all_pages().order_by("position", "pk").values_list("source", "folder", "pk", "title")
    ):
        if key not in trees:
            trees[key] = _Tree()
        trees[key].add(folder, PageNode(page_id, title))
    configured = {source.key: source.label for source in sources.configured()}
    keys = [key for key in configured if key in trees] + sorted(trees.keys() - configured.keys())
    return [
        SourceTree(key, configured.get(key, key), trees[key].ordered_folders(), trees[key].pages)
        for key in keys
    ]


def backlinks(page: Page) -> list[Backlink]:
    groups = (
        _links_between_pages()
        .filter(target_page_id=page.pk)
        .values("page_id", "page__title", "page__folder", "page__position")
        .annotate(count=Count("pk"))
        .order_by("page__position", "page_id")
    )
    return [
        Backlink(row["page_id"], row["page__title"], row["page__folder"], row["count"])
        for row in groups
    ]


def _links_between_pages() -> QuerySet[PageLink]:
    return PageLink.objects.filter(target_page_id__isnull=False).exclude(
        page_id=F("target_page_id")
    )


def related_pages(page: Page) -> list[RelatedPage]:
    links = _links_between_pages().filter(Q(page_id=page.pk) | Q(target_page_id=page.pk))
    outgoing: set[UUID] = set()
    incoming: set[UUID] = set()
    for origin, target in links.values_list("page_id", "target_page_id"):
        if origin == page.pk:
            outgoing.add(target)
        else:
            incoming.add(origin)

    directions = dict.fromkeys(outgoing - incoming, LinkDirection.OUT)
    directions.update(dict.fromkeys(incoming - outgoing, LinkDirection.IN))
    directions.update(dict.fromkeys(outgoing & incoming, LinkDirection.BOTH))
    others = (
        all_pages()
        .filter(pk__in=directions)
        .order_by("position", "pk")
        .values_list("pk", "title", "source", "folder")
    )
    return [
        RelatedPage(pk, title, sources.location_of(source, folder), directions[pk])
        for pk, title, source, folder in others
    ]


def link_sections(page: Page) -> dict[UUID, list[LinkSection]]:
    heading = (
        PageHeading.objects.filter(page_id=OuterRef("page_id"), line__lte=OuterRef("line"))
        .order_by("-line", "-order")
        .values("order")[:1]
    )
    links = (
        _links_between_pages()
        .filter(target_page_id=page.pk)
        .annotate(section=Subquery(heading))
        .order_by("page_id", "line", "order")
        .values_list("page_id", "section", "status")
    )
    sections: dict[UUID, list[LinkSection]] = {}
    seen: set[tuple[UUID, LinkStatus]] = set()
    for origin, section, raw_status in links:
        status = LinkStatus(raw_status)
        if (origin, status) in seen:
            continue
        seen.add((origin, status))
        sections.setdefault(origin, []).append(LinkSection(section, status))
    return sections
