"""Sources, their fetched items, and saved articles."""

from typing import cast
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.feed import adapters, selectors, services
from apps.feed.models import Article, Item, Source
from apps.feed.schemas import (
    ArticleIn,
    ArticleOut,
    ArticlePatch,
    EntryFilters,
    FetchIn,
    FetchOut,
    FetchResultOut,
    ItemOut,
    MarkIn,
    MarkOut,
    SaveIn,
    SaveOut,
    SourceIn,
    SourceOut,
    SourcePatch,
)
from apps.vault import services as vault
from apps.vault.schemas import ErrorOut
from shared.api_date import ApiDate
from shared.privacy import nsfw_only, request_mode

feed_router = Router(tags=["feed"])


@feed_router.get("/sources", response=list[SourceOut], summary="Feed sources visible in this mode")
@paginate(LimitOffsetPagination)
def list_sources(request: HttpRequest, filters: Query[EntryFilters]) -> QuerySet[Source]:
    return selectors.list_sources(
        mode=request_mode(request), tag_ids=filters.tags, favorite=filters.favorite
    )


@feed_router.post("/sources", response={201: SourceOut, 400: ErrorOut}, summary="Add a feed source")
def create_source(request: HttpRequest, payload: SourceIn) -> Status[Source]:
    mode = request_mode(request)
    vault.check_nsfw(Source.entry_kind(), mode=mode, nsfw=nsfw_only(request))
    source = services.create_source(
        mode=mode, now=vault.clock.now(), url=payload.url,
        names=[vault.NewName(name.text, name.language) for name in payload.names],
    )  # fmt: skip
    return Status(201, source)


@feed_router.get("/sources/{entry_id}", response={200: SourceOut, 404: ErrorOut})
def get_source(request: HttpRequest, entry_id: UUID) -> Source:
    return selectors.get_source(entry_id, mode=request_mode(request))


@feed_router.patch("/sources/{entry_id}", response={200: SourceOut, 400: ErrorOut, 404: ErrorOut})
def update_source(request: HttpRequest, entry_id: UUID, payload: SourcePatch) -> Source:
    return services.update_source(
        entry_id, mode=request_mode(request), now=vault.clock.now(),
        changes=payload.model_dump(exclude_unset=True),
    )  # fmt: skip


@feed_router.post("/fetch", response={200: FetchOut, 404: ErrorOut})
def fetch_sources(request: HttpRequest, payload: FetchIn) -> FetchOut:
    run = services.fetch_sources(
        payload.source_ids, mode=request_mode(request), now=vault.clock.now(),
        fetcher=adapters.feed_fetcher(),
    )  # fmt: skip
    return FetchOut(
        summary=run.summary_text(),
        results=[
            FetchResultOut(
                source_id=result.source_id, outcome=result.outcome,
                message=result.message(), new_count=result.new_count,
            )
            for result in run.results
        ],
    )  # fmt: skip


@feed_router.get(
    "/items", response=list[ItemOut], summary="Fetched items from visible feed sources"
)
@paginate(LimitOffsetPagination)
def list_items(
    request: HttpRequest, source: UUID | None = None, since: ApiDate | None = None,
    read: bool | None = None,
) -> QuerySet[Item]:  # fmt: skip
    return selectors.list_items(
        mode=request_mode(request), source_id=source, since=since, read=read
    )


@feed_router.post("/items/read", response={200: MarkOut, 404: ErrorOut})
def mark_items(request: HttpRequest, payload: MarkIn) -> MarkOut:
    changed = services.mark_items(
        payload.item_ids, mode=request_mode(request), read=payload.read, now=vault.clock.now()
    )
    return MarkOut(changed=changed)


@feed_router.post("/items/save", response={200: SaveOut, 400: ErrorOut, 404: ErrorOut})
def save_items(request: HttpRequest, payload: SaveIn) -> SaveOut:
    mode = request_mode(request)
    vault.check_nsfw(Article.entry_kind(), mode=mode, nsfw=nsfw_only(request))  # it adds articles
    now = vault.clock.now()
    result = services.save_pictures(
        services.save_items(payload.item_ids, mode=mode, now=now),
        mode=mode, now=now, fetcher=adapters.picture_fetcher(),
    )  # fmt: skip
    return SaveOut(
        saved=list(result.saved), already_saved=result.already_saved, no_link=result.no_link,
        no_picture=result.no_picture, message=result.message(),
    )  # fmt: skip


@feed_router.get(
    "/articles", response=list[ArticleOut], summary="Saved articles visible in this mode"
)
@paginate(LimitOffsetPagination)
def list_articles(request: HttpRequest, filters: Query[EntryFilters]) -> QuerySet[Article]:
    return selectors.list_articles(
        mode=request_mode(request), tag_ids=filters.tags, favorite=filters.favorite
    )


@feed_router.post("/articles", response={201: ArticleOut, 400: ErrorOut}, summary="Save an article")
def create_article(request: HttpRequest, payload: ArticleIn) -> Status[Article]:
    mode = request_mode(request)
    vault.check_nsfw(Article.entry_kind(), mode=mode, nsfw=nsfw_only(request))
    article = services.create_article(
        mode=mode, now=vault.clock.now(), url=payload.url,
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        summary=payload.summary, published_at=payload.published_at,
    )  # fmt: skip
    return Status(201, article)


@feed_router.get("/articles/{entry_id}", response={200: ArticleOut, 404: ErrorOut})
def get_article(request: HttpRequest, entry_id: UUID) -> Article:
    return selectors.get_article(entry_id, mode=request_mode(request))


@feed_router.patch("/articles/{entry_id}", response={200: ArticleOut, 400: ErrorOut, 404: ErrorOut})
def update_article(request: HttpRequest, entry_id: UUID, payload: ArticlePatch) -> Article:
    return services.update_article(
        entry_id, mode=request_mode(request), now=vault.clock.now(),
        changes=cast(services.ArticleChanges, payload.model_dump(exclude_unset=True)),
    )  # fmt: skip
