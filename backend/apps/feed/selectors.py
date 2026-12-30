from __future__ import annotations

from collections.abc import Collection, Sequence
from datetime import date, datetime, time
from typing import Literal
from uuid import UUID

from django.db.models import Count, Exists, F, IntegerField, OuterRef, QuerySet, Subquery
from django.db.models.functions import Coalesce
from django.utils import timezone

from apps.feed.models import (
    ITEM_COUNT,
    SAVED,
    SOURCE_NAME,
    UNREAD_COUNT,
    Article,
    FetchState,
    Item,
    Source,
)
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode
from shared.text import normalize_name


class ItemNotFound(vault.NotFoundError):
    """An item is missing or its source is not visible and live."""


def list_sources(
    *, mode: PrivacyMode, tag_ids: Sequence[UUID] = (), favorite: bool | None = None
) -> QuerySet[Source]:
    sources = Source.objects.order_by("-updated_at", "-created_at", "-id")
    if favorite is not None:
        sources = sources.filter(favorite=favorite)
    items = _visible_items(mode=mode).filter(source_id=OuterRef("pk"))
    return (
        vault.entry_rows(sources, mode=mode, tag_ids=tag_ids)
        .select_related("fetchstate")
        .annotate(
            **{
                ITEM_COUNT: _count_per_source(items),
                UNREAD_COUNT: _count_per_source(items.filter(read_at__isnull=True)),
            }
        )
    )


def _count_per_source(items: QuerySet[Item]) -> Coalesce:
    count = items.order_by().values("source").annotate(total=Count("pk")).values("total")
    return Coalesce(Subquery(count, output_field=IntegerField()), 0)


def get_source(entry_id: UUID, *, mode: PrivacyMode) -> Source:
    source = list_sources(mode=mode).filter(pk=entry_id).first()
    if source is None:
        raise vault.EntryNotFound
    return source


def sources_to_fetch(source_ids: Sequence[UUID], *, mode: PrivacyMode) -> list[Source]:
    sources = list_sources(mode=mode)
    if not source_ids:
        return list(sources)
    found = sources.in_bulk(source_ids)
    if len(found) != len(set(source_ids)):
        raise vault.EntryNotFound
    return list(found.values())


def visible_source_ids(source_ids: Sequence[UUID], *, mode: PrivacyMode) -> set[UUID]:
    sources = vault.visible(Source.objects.filter(pk__in=source_ids), mode=mode)
    return set(sources.values_list("pk", flat=True))


def current_fetch_state(source: Source) -> FetchState | None:
    """The stored fetch state only if it belongs to the source's current address."""
    state: FetchState | None = getattr(source, "fetchstate", None)
    if state is None or state.fetched_url != source.url:
        return None
    return state


def live_address(source_id: UUID, *, mode: PrivacyMode) -> str | None:
    """The address of a live source, or None when it is missing or in the trash."""
    return (
        vault.visible(Source.objects.filter(pk=source_id), mode=mode)
        .values_list("url", flat=True)
        .first()
    )


def stored_address(source_id: UUID, *, mode: PrivacyMode) -> str | None:
    """The address of a source, in the trash too: for a sync check, never for a page."""
    source = Source.objects.filter(pk=source_id)
    rows = vault.visible(source, mode=mode) | vault.in_trash(source, mode=mode)
    return rows.values_list("url", flat=True).first()


def source_address_match(
    url: str, *, mode: PrivacyMode, excluding: UUID | None
) -> Literal["visible", "hidden"] | None:
    """The exact-match rule may report a hidden match without identifying it."""
    matches = Source.objects.filter(url=url)
    if excluding is not None:
        matches = matches.exclude(pk=excluding)
    if vault.visible(matches, mode=mode).exists():
        return "visible"
    if (
        mode is not PrivacyMode.PRIVATE
        and vault.visible(matches, mode=PrivacyMode.PRIVATE).exists()
    ):
        return "hidden"
    return None


def list_articles(
    *, mode: PrivacyMode, tag_ids: Sequence[UUID] = (), favorite: bool | None = None
) -> QuerySet[Article]:
    articles = Article.objects.order_by("-created_at", "-id")
    if favorite is not None:
        articles = articles.filter(favorite=favorite)
    return vault.entry_rows(articles, mode=mode, tag_ids=tag_ids)


def get_article(entry_id: UUID, *, mode: PrivacyMode) -> Article:
    article = list_articles(mode=mode).filter(pk=entry_id).first()
    if article is None:
        raise vault.EntryNotFound
    return article


def _visible_items(queryset: QuerySet[Item] | None = None, *, mode: PrivacyMode) -> QuerySet[Item]:
    base = Item.objects.all() if queryset is None else queryset
    return vault.visible_children(base, mode=mode, owner="source").filter(
        source__fetchstate__fetched_url=F("source__url")
    )


def items_for_fetch(source_id: UUID, *, mode: PrivacyMode) -> QuerySet[Item]:
    # All stored items of the visible source, regardless of FetchState, so a moved
    # source's old items can be deleted and a first fetch can count its new items.
    return vault.visible_children(
        Item.objects.filter(source_id=source_id), mode=mode, owner="source"
    )


def _linked_articles(*, mode: PrivacyMode) -> QuerySet[Article]:
    return vault.visible(Article.objects.exclude(url=""), mode=mode)


def _with_item_fields(items: QuerySet[Item], *, mode: PrivacyMode) -> QuerySet[Item]:
    source = vault.entry_rows(Source.objects.filter(pk=OuterRef("source_id")), mode=mode)
    articles = _linked_articles(mode=mode).filter(url=OuterRef("url"))
    return items.annotate(
        **{
            SAVED: Exists(articles),
            SOURCE_NAME: Subquery(source.values(vault.PRIMARY_NAME)[:1]),
        }
    )


def list_items(
    *, mode: PrivacyMode, source_id: UUID | None = None, since: date | None = None,
    read: bool | None = None,
) -> QuerySet[Item]:  # fmt: skip
    items = _visible_items(mode=mode)
    if source_id is not None:
        items = items.filter(source_id=source_id)
    if read is not None:
        items = items.filter(read_at__isnull=not read)
    if since is not None and since > date.min:
        items = items.filter(sort_at__gte=timezone.make_aware(datetime.combine(since, time.min)))
    return _with_item_fields(items, mode=mode).order_by("-sort_at", "id")


def search_items(queryset: QuerySet[Item], text: str, *, mode: PrivacyMode) -> QuerySet[Item]:
    visible = _visible_items(queryset, mode=mode)
    items = _with_item_fields(visible, mode=mode)
    term = normalize_name(text)
    if not term:
        return items
    ids = [
        pk
        for pk, title, summary in items.values_list("pk", "title", "summary").iterator()
        if term in normalize_name(f"{title} {summary}")
    ]
    return items.filter(pk__in=ids)


def saved_item_ids(item_ids: Collection[UUID], *, mode: PrivacyMode) -> set[UUID]:
    linked_urls = _linked_articles(mode=mode).values("url")
    return set(
        _visible_items(Item.objects.filter(pk__in=item_ids), mode=mode)
        .filter(url__in=linked_urls)
        .values_list("pk", flat=True)
    )


def items_to_save(item_ids: Sequence[UUID], *, mode: PrivacyMode) -> list[Item]:
    ids = dict.fromkeys(item_ids)
    found = list_items(mode=mode).select_related("source").in_bulk(ids)
    if len(found) != len(ids):
        raise ItemNotFound
    return [found[item_id] for item_id in ids]


def items_to_mark(item_ids: Collection[UUID], *, mode: PrivacyMode) -> QuerySet[Item]:
    ids = set(item_ids)
    items = _visible_items(Item.objects.filter(pk__in=ids), mode=mode)
    if items.count() != len(ids):
        raise ItemNotFound
    return items
