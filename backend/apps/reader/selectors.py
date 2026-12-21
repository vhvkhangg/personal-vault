"""Read the local index through the source-level visibility rule."""

from __future__ import annotations

from dataclasses import dataclass, field
from enum import StrEnum
from uuid import UUID

from django.db.models import Count, F, OuterRef, Q, QuerySet, Subquery

from apps.reader import sources
from apps.reader.models import LinkStatus as LinkStatus
from apps.reader.models import Page, PageHeading, PageLink
from shared.privacy import PrivacyMode, Sensitivity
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


def visible_pages(*, mode: PrivacyMode) -> QuerySet[Page]:
    pages = Page.objects.all()
    if mode is PrivacyMode.PRIVATE:
        return pages
    public = [
        source.key
        for source in sources.configured()
        if sources.sensitivity_of(source.key) is Sensitivity.PUBLIC
    ]
    return pages.filter(source__in=public)


def get_page(page_id: UUID, *, mode: PrivacyMode) -> tuple[Page, tuple[PageHeading, ...]]:
    try:
        page = visible_pages(mode=mode).get(pk=page_id)
    except Page.DoesNotExist:
        raise PageNotFound from None
    headings = page.headings.filter(page_id__in=visible_pages(mode=mode).values("pk")).order_by(
        "order"
    )
    return page, tuple(headings)


def page_tree(*, mode: PrivacyMode) -> list[SourceTree]:
    trees: dict[str, _Tree] = {}
    for key, folder, page_id, title in (
        visible_pages(mode=mode)
        .order_by("position", "pk")
        .values_list("source", "folder", "pk", "title")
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


def backlinks(page: Page, *, mode: PrivacyMode) -> list[Backlink]:
    visible = visible_pages(mode=mode)
    groups = (
        PageLink.objects.filter(page_id__in=visible, target_page_id__in=visible.filter(pk=page.pk))
        .exclude(page_id=page.pk)
        .values("page_id", "page__title", "page__folder", "page__position")
        .annotate(count=Count("pk"))
        .order_by("page__position", "page_id")
    )
    return [
        Backlink(row["page_id"], row["page__title"], row["page__folder"], row["count"])
        for row in groups
    ]


def _visible_links(*, mode: PrivacyMode) -> QuerySet[PageLink]:
    visible = visible_pages(mode=mode)
    return PageLink.objects.filter(page_id__in=visible, target_page_id__in=visible).exclude(
        page_id=F("target_page_id")
    )


def related_pages(page: Page, *, mode: PrivacyMode) -> list[RelatedPage]:
    links = _visible_links(mode=mode).filter(Q(page_id=page.pk) | Q(target_page_id=page.pk))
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
        visible_pages(mode=mode)
        .filter(pk__in=directions)
        .order_by("position", "pk")
        .values_list("pk", "title", "source", "folder")
    )
    return [
        RelatedPage(pk, title, sources.location_of(source, folder), directions[pk])
        for pk, title, source, folder in others
    ]


def link_sections(page: Page, *, mode: PrivacyMode) -> dict[UUID, list[LinkSection]]:
    heading = (
        PageHeading.objects.filter(page_id=OuterRef("page_id"), line__lte=OuterRef("line"))
        .order_by("-line", "-order")
        .values("order")[:1]
    )
    links = (
        _visible_links(mode=mode)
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
