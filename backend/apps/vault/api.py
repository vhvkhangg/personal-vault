"""Entries, names and dedup API (docs/modules/vault.md). Writes come with Phase 3."""

# No `from __future__ import annotations`: ninja builds query-parameter models from the
# real types (Python 3.14 already evaluates annotations lazily).
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router
from ninja.pagination import LimitOffsetPagination, paginate

from apps.vault import selectors
from apps.vault.models import Entry, EntryName, Tag
from apps.vault.schemas import (
    DedupIn,
    DedupOut,
    EntryOut,
    EntryTagOut,
    ErrorOut,
    NameMatchOut,
    NameOut,
    TagGroupOut,
    TagOut,
)
from shared.privacy import request_mode

router = Router(tags=["entries"])
MAX_TAG_FILTER = 20  # one query join per tag; more is never a real filter


@router.get("", response=list[EntryOut], summary="Entries visible in the current mode")
@paginate(LimitOffsetPagination)
def list_entries(
    request: HttpRequest,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> QuerySet[Entry]:
    # `tags`: tag ids (UUIDs, never names); entries must have all of them.
    return selectors.list_entries(mode=request_mode(request), tag_ids=tags)


@router.get("/{entry_id}", response={200: EntryOut, 404: ErrorOut}, summary="One entry")
def get_entry(request: HttpRequest, entry_id: UUID) -> Entry:
    # EntryNotFound becomes the same 404 for hidden and missing ids (config/api.py).
    return selectors.get_entry(entry_id, mode=request_mode(request))


@router.get("/{entry_id}/names", response={200: list[NameOut], 404: ErrorOut}, summary="Names")
def list_names(request: HttpRequest, entry_id: UUID) -> QuerySet[EntryName]:
    return selectors.list_names(entry_id, mode=request_mode(request))


dedup_router = Router(tags=["dedup"])


@dedup_router.post("", response=DedupOut, summary="Is this name already in the vault?")
def dedup(request: HttpRequest, payload: DedupIn) -> DedupOut:
    # POST so the name never appears in a URL, browser history or server log.
    # The schema guarantees kind is None exactly when all_kinds is set.
    result = selectors.find_duplicates(payload.text, mode=request_mode(request), kind=payload.kind)
    return DedupOut(
        exact=[NameMatchOut(**vars(match)) for match in result.exact],
        similar=[NameMatchOut(**vars(match)) for match in result.similar],
        private_exact=result.private_exact,
        private_similar=result.private_similar,
        message=result.message,
    )


@router.get("/{entry_id}/tags", response={200: list[EntryTagOut], 404: ErrorOut}, summary="Tags")
def list_entry_tags(request: HttpRequest, entry_id: UUID) -> QuerySet[Tag]:
    return selectors.list_entry_tags(entry_id, mode=request_mode(request))


tags_router = Router(tags=["tags"])


@tags_router.get("", response=list[TagGroupOut], summary="Tag groups and visible tags")
def list_tag_groups(request: HttpRequest) -> list[TagGroupOut]:
    return [
        TagGroupOut(
            id=group.id,
            name=group.name,
            single_choice=group.single_choice,
            tags=[TagOut(**vars(tag)) for tag in group.tags],
        )
        for group in selectors.list_tag_groups(mode=request_mode(request))
    ]
