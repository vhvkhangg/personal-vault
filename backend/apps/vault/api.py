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
from apps.vault.models import Entry, EntryName, ReferenceItem, Tag, WorkArc, WorkRun
from apps.vault.schemas import (
    MAX_TAG_FILTER,
    ArcEndIn,
    ArcIn,
    ArcOut,
    ArcPatch,
    CountryOut,
    CurrencyOut,
    DedupIn,
    DedupOut,
    EntryOut,
    EntryTagOut,
    ErrorOut,
    FavoriteIn,
    GlobalSearchOut,
    ModuleSearchIn,
    ModuleSearchOut,
    NameMatchOut,
    NameOut,
    NewNameIn,
    NsfwIn,
    RatingIn,
    ReferenceOut,
    RunIn,
    RunOut,
    RunPatch,
    SearchIn,
    TagGroupOut,
    TagOut,
    TrashItemOut,
)
from apps.vault.selectors import ReferenceList
from shared.privacy import nsfw_only, request_mode
from shared.work_place import RangeEnd

router = Router(tags=["entries"])


@router.get("", response=list[EntryOut], summary="Entries visible in the current mode")
@paginate(LimitOffsetPagination)
def list_entries(
    request: HttpRequest,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> QuerySet[Entry]:
    # `tags`: tag ids (UUIDs, never names); entries must have all of them.
    return selectors.list_entries(
        mode=request_mode(request), only_nsfw=nsfw_only(request), tag_ids=tags
    )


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
        nsfw_exact=result.nsfw_exact,
        nsfw_similar=result.nsfw_similar,
        message=result.message,
    )


@router.get("/{entry_id}/tags", response={200: list[EntryTagOut], 404: ErrorOut}, summary="Tags")
def list_entry_tags(request: HttpRequest, entry_id: UUID) -> list[Tag]:
    return selectors.list_entry_tags(entry_id, mode=request_mode(request))


tags_router = Router(tags=["tags"])


@tags_router.get("", response=list[TagGroupOut], summary="Tag groups and visible tags")
def list_tag_groups(request: HttpRequest) -> list[TagGroupOut]:
    groups = selectors.list_tag_groups(mode=request_mode(request), only_nsfw=nsfw_only(request))
    return [
        TagGroupOut(
            id=group.id,
            name=group.name,
            single_choice=group.single_choice,
            tags=[TagOut(**vars(tag)) for tag in group.tags],
        )
        for group in groups
    ]


@router.post(
    "/{entry_id}/trash",
    response={200: TrashItemOut, 400: ErrorOut, 404: ErrorOut},
    summary="Move to trash",
)
def trash_entry(request: HttpRequest, entry_id: UUID) -> Entry:
    return services.trash_entry(entry_id, mode=request_mode(request), now=services.clock.now())


trash_router = Router(tags=["trash"])


@trash_router.get("", response=list[TrashItemOut], summary="Trashed entries in this mode")
@paginate(LimitOffsetPagination)
def list_trash(request: HttpRequest) -> QuerySet[Entry]:
    return selectors.list_trash(mode=request_mode(request), only_nsfw=nsfw_only(request))


@trash_router.post("/empty", response={204: None}, summary="Empty the trash (what it lists)")
def empty_trash(request: HttpRequest) -> Status[None]:
    # Registered before "/{entry_id}": the other way round, "/trash/empty" matched that
    # route and answered 405 (seen in test_trash_api).
    # No count in the answer: PUBLIC mode must not learn how many NSFW entries remain.
    services.empty_trash(mode=request_mode(request), only_nsfw=nsfw_only(request))
    return Status(204, None)


@trash_router.post(
    "/{entry_id}/restore",
    response={200: EntryOut, 400: ErrorOut, 404: ErrorOut},
    summary="Restore",
)
def restore_entry(request: HttpRequest, entry_id: UUID) -> Entry:
    return services.restore_entry(entry_id, mode=request_mode(request), now=services.clock.now())


@trash_router.delete(
    "/{entry_id}", response={204: None, 400: ErrorOut, 404: ErrorOut}, summary="Delete for good"
)
def purge_entry(request: HttpRequest, entry_id: UUID) -> Status[None]:
    services.purge_entry(entry_id, mode=request_mode(request))
    return Status(204, None)


search_router = Router(tags=["search"])


# POST, so the words never reach a URL, browser history or server log (docs/privacy.md).
@search_router.post("", response=GlobalSearchOut, summary="Search every module (grouped)")
def search_global(request: HttpRequest, payload: SearchIn) -> selectors.GlobalResults:
    return selectors.search_global(
        payload.text,
        mode=request_mode(request),
        only_nsfw=nsfw_only(request),
        tag_ids=payload.tags,
    )


@search_router.post("/module", response=ModuleSearchOut, summary="Search one module (a page)")
def search_module(request: HttpRequest, payload: ModuleSearchIn) -> selectors.SearchPage:
    return selectors.search_module(
        payload.text,
        mode=request_mode(request),
        only_nsfw=nsfw_only(request),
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


# --- writes on any entry's shared parts: names, tags, rating, favourite (Phase 3) ----
# Every id resolves through the mode-aware selectors inside the services, so a hidden
# or trashed id answers exactly like a missing one (one 404, config/api.py).


@router.post(
    "/{entry_id}/names", response={201: NameOut, 400: ErrorOut, 404: ErrorOut}, summary="Add a name"
)
def add_name(request: HttpRequest, entry_id: UUID, payload: NewNameIn) -> Status[EntryName]:
    name = services.add_name(
        entry_id,
        mode=request_mode(request),
        text=payload.text,
        language=payload.language,
        primary=payload.primary,
        now=services.clock.now(),
    )
    return Status(201, name)


names_router = Router(tags=["names"])


@names_router.delete(
    "/{name_id}", response={204: None, 400: ErrorOut, 404: ErrorOut}, summary="Remove a name"
)
def remove_name(request: HttpRequest, name_id: UUID) -> Status[None]:
    services.remove_name(name_id, mode=request_mode(request), now=services.clock.now())
    return Status(204, None)


@names_router.post(
    "/{name_id}/primary",
    response={200: NameOut, 400: ErrorOut, 404: ErrorOut},
    summary="Make it the main name",
)
def set_primary_name(request: HttpRequest, name_id: UUID) -> EntryName:
    return services.set_primary_name(name_id, mode=request_mode(request), now=services.clock.now())


@router.put(
    "/{entry_id}/tags/{tag_id}",
    response={204: None, 400: ErrorOut, 404: ErrorOut},
    summary="Put a tag on it",
)
def tag_entry(request: HttpRequest, entry_id: UUID, tag_id: UUID) -> Status[None]:
    # In PUBLIC mode a tag only NSFW entries have answers like an unknown one.
    services.tag_entry(entry_id, tag_id, mode=request_mode(request), now=services.clock.now())
    return Status(204, None)


@router.delete(
    "/{entry_id}/tags/{tag_id}",
    response={204: None, 400: ErrorOut, 404: ErrorOut},
    summary="Take a tag off",
)
def untag_entry(request: HttpRequest, entry_id: UUID, tag_id: UUID) -> Status[None]:
    services.untag_entry(entry_id, tag_id, mode=request_mode(request), now=services.clock.now())
    return Status(204, None)


@router.put(
    "/{entry_id}/rating", response={200: EntryOut, 400: ErrorOut, 404: ErrorOut}, summary="Rate it"
)
def set_rating(request: HttpRequest, entry_id: UUID, payload: RatingIn) -> Entry:
    return services.set_rating(
        entry_id, mode=request_mode(request), rating=payload.rating, now=services.clock.now()
    )


@router.put(
    "/{entry_id}/favorite",
    response={200: EntryOut, 400: ErrorOut, 404: ErrorOut},
    summary="Mark as favourite",
)
def set_favorite(request: HttpRequest, entry_id: UUID, payload: FavoriteIn) -> Entry:
    return services.set_favorite(
        entry_id, mode=request_mode(request), favorite=payload.favorite, now=services.clock.now()
    )


@router.put(
    "/{entry_id}/nsfw",
    response={204: None, 400: ErrorOut, 404: ErrorOut},
    summary="Mark it NSFW or take the mark off (needs the PIN)",
)
def set_nsfw(request: HttpRequest, entry_id: UUID, payload: NsfwIn) -> Status[None]:
    services.set_nsfw(
        entry_id, mode=request_mode(request), nsfw=payload.nsfw, now=services.clock.now()
    )
    return Status(204, None)


# --- reading runs (docs/modules/vault.md → Reading runs) -------------------------------


@router.get("/{entry_id}/runs", response={200: list[RunOut], 404: ErrorOut}, summary="Runs")
def list_runs(request: HttpRequest, entry_id: UUID) -> list[WorkRun]:
    return selectors.list_runs(entry_id, mode=request_mode(request))


@router.post(
    "/{entry_id}/runs", response={201: RunOut, 400: ErrorOut, 404: ErrorOut}, summary="Add a run"
)
def add_run(request: HttpRequest, entry_id: UUID, payload: RunIn) -> Status[WorkRun]:
    run = services.add_run(
        entry_id,
        mode=request_mode(request),
        now=services.clock.now(),
        run=services.RunData(
            status=payload.status,
            started_on=payload.started_on,
            ended_on=payload.ended_on,
            note=payload.note,
        ),
    )
    return Status(201, run)


runs_router = Router(tags=["runs"])


@runs_router.patch(
    "/{run_id}", response={200: RunOut, 400: ErrorOut, 404: ErrorOut}, summary="Change a run"
)
def update_run(request: HttpRequest, run_id: UUID, payload: RunPatch) -> WorkRun:
    return services.update_run(
        run_id,
        mode=request_mode(request),
        now=services.clock.now(),
        changes=payload.dict(exclude_unset=True),
    )


@runs_router.delete("/{run_id}", response={204: None, 404: ErrorOut}, summary="Remove a run")
def remove_run(request: HttpRequest, run_id: UUID) -> Status[None]:
    services.remove_run(run_id, mode=request_mode(request), now=services.clock.now())
    return Status(204, None)


# --- stages of a story or film (docs/modules/work-parts.md → Services, reads, API) -----


def _arc_end_in(end: ArcEndIn | None) -> RangeEnd | None:
    return None if end is None else RangeEnd(end.group, end.number)


@router.get("/{entry_id}/arcs", response={200: list[ArcOut], 404: ErrorOut}, summary="Stages")
def list_arcs(request: HttpRequest, entry_id: UUID) -> list[WorkArc]:
    return selectors.list_arcs(entry_id, mode=request_mode(request))


@router.post(
    "/{entry_id}/arcs",
    response={201: ArcOut, 400: ErrorOut, 404: ErrorOut},
    summary="Add a stage",
)
def add_arc(request: HttpRequest, entry_id: UUID, payload: ArcIn) -> Status[WorkArc]:
    arc = services.add_arc(
        entry_id,
        mode=request_mode(request),
        name=payload.name,
        first=_arc_end_in(payload.first),
        last=_arc_end_in(payload.last),
        summary=payload.summary,
    )
    return Status(201, arc)


arcs_router = Router(tags=["arcs"])


@arcs_router.patch(
    "/{arc_id}", response={200: ArcOut, 400: ErrorOut, 404: ErrorOut}, summary="Change a stage"
)
def update_arc(request: HttpRequest, arc_id: UUID, payload: ArcPatch) -> WorkArc:
    changes: dict[str, object] = payload.dict(exclude_unset=True)
    if "first" in payload.model_fields_set:
        changes["first"] = _arc_end_in(payload.first)
    if "last" in payload.model_fields_set:
        changes["last"] = _arc_end_in(payload.last)
    return services.update_arc(arc_id, mode=request_mode(request), changes=changes)


@arcs_router.delete("/{arc_id}", response={204: None, 404: ErrorOut}, summary="Remove a stage")
def remove_arc(request: HttpRequest, arc_id: UUID) -> Status[None]:
    services.remove_arc(arc_id, mode=request_mode(request))
    return Status(204, None)
