"""Vault API: entries, names, dedup, tags, trash, search and reference lists
(docs/modules/vault.md, slices 3 to 8).

Module writes come with each module; trash writes are here because they work for every
kind. Handlers are thin: parse, call one selector or service, return a schema.
"""

# No `from __future__ import annotations`: ninja builds query-parameter models from the
# real types (Python 3.14 already evaluates annotations lazily).
from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.vault import selectors, services
from apps.vault.models import Entry, EntryName, ReferenceItem, Tag
from apps.vault.schemas import (
    MAX_TAG_FILTER,
    CountryOut,
    CurrencyOut,
    DedupIn,
    DedupOut,
    EntryOut,
    EntryTagOut,
    ErrorOut,
    GlobalSearchOut,
    ModuleSearchIn,
    ModuleSearchOut,
    NameMatchOut,
    NameOut,
    ReferenceOut,
    SearchIn,
    TagGroupOut,
    TagOut,
    TrashItemOut,
)
from apps.vault.selectors import ReferenceList
from shared.privacy import request_mode

router = Router(tags=["entries"])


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
def list_entry_tags(request: HttpRequest, entry_id: UUID) -> list[Tag]:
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


@router.post(
    "/{entry_id}/trash", response={200: TrashItemOut, 404: ErrorOut}, summary="Move to trash"
)
def trash_entry(request: HttpRequest, entry_id: UUID) -> Entry:
    return services.trash_entry(entry_id, mode=request_mode(request), now=services.clock.now())


trash_router = Router(tags=["trash"])


@trash_router.get("", response=list[TrashItemOut], summary="Trashed entries in this mode")
@paginate(LimitOffsetPagination)
def list_trash(request: HttpRequest) -> QuerySet[Entry]:
    return selectors.list_trash(mode=request_mode(request))


@trash_router.post("/empty", response={204: None}, summary="Empty the trash (this mode)")
def empty_trash(request: HttpRequest) -> Status[None]:
    # Registered before "/{entry_id}": the other way round, "/trash/empty" matched that
    # route and answered 405 (seen in test_trash_api).
    # No count in the answer: PUBLIC mode must not learn how many PRIVATE entries remain.
    services.empty_trash(mode=request_mode(request))
    return Status(204, None)


@trash_router.post(
    "/{entry_id}/restore", response={200: EntryOut, 404: ErrorOut}, summary="Restore"
)
def restore_entry(request: HttpRequest, entry_id: UUID) -> Entry:
    return services.restore_entry(entry_id, mode=request_mode(request), now=services.clock.now())


@trash_router.delete("/{entry_id}", response={204: None, 404: ErrorOut}, summary="Delete for good")
def purge_entry(request: HttpRequest, entry_id: UUID) -> Status[None]:
    services.purge_entry(entry_id, mode=request_mode(request))
    return Status(204, None)


search_router = Router(tags=["search"])


# POST, so the words never reach a URL, browser history or server log (docs/privacy.md).
@search_router.post("", response=GlobalSearchOut, summary="Search every module (grouped)")
def search_global(request: HttpRequest, payload: SearchIn) -> selectors.GlobalResults:
    return selectors.search_global(payload.text, mode=request_mode(request), tag_ids=payload.tags)


@search_router.post("/module", response=ModuleSearchOut, summary="Search one module (a page)")
def search_module(request: HttpRequest, payload: ModuleSearchIn) -> selectors.SearchPage:
    return selectors.search_module(
        payload.text,
        mode=request_mode(request),
        module=payload.module,
        tag_ids=payload.tags,
        limit=payload.limit,
        offset=payload.offset,
    )


reference_router = Router(tags=["reference"])


@reference_router.get("/countries", response=list[CountryOut], summary="Countries (ISO 3166-1)")
def list_countries(request: HttpRequest) -> list[ReferenceItem]:
    return selectors.list_reference(ReferenceList.COUNTRY, mode=request_mode(request))


@reference_router.get("/languages", response=list[ReferenceOut], summary="Languages (ISO 639-1)")
def list_languages(request: HttpRequest) -> list[ReferenceItem]:
    return selectors.list_reference(ReferenceList.LANGUAGE, mode=request_mode(request))


@reference_router.get("/currencies", response=list[CurrencyOut], summary="Currencies (ISO 4217)")
def list_currencies(request: HttpRequest) -> list[ReferenceItem]:
    return selectors.list_reference(ReferenceList.CURRENCY, mode=request_mode(request))
