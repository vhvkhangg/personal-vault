"""Read the local index through the source-level visibility rule."""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from django.db.models import Count, Prefetch, QuerySet

from apps.reader import sources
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
        source.key for source in sources.configured() if source.sensitivity is Sensitivity.PUBLIC
    ]
    return pages.filter(source__in=public)


def get_page(page_id: UUID, *, mode: PrivacyMode) -> Page:
    try:
        return (
            visible_pages(mode=mode)
            .prefetch_related(Prefetch("headings", queryset=PageHeading.objects.order_by("order")))
            .get(pk=page_id)
        )
    except Page.DoesNotExist:
        raise PageNotFound from None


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
