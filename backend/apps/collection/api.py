"""The collection and item routes. Name, tags, favourite and trash use the vault API."""

from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.collection import selectors, services
from apps.collection.models import Collection
from apps.collection.schemas import (
    CollectionFilters,
    CollectionIn,
    CollectionItemOut,
    CollectionOut,
    CollectionPatch,
    HeldInOut,
    ItemIn,
    ItemPatch,
)
from apps.vault import services as vault
from apps.vault.schemas import ErrorOut
from shared.privacy import nsfw_only, request_mode

router = Router(tags=["collections"])
items_router = Router(tags=["collections"])
held_in_router = Router(tags=["collections"])  # under `/entries`: `vault` imports no module


@router.get("", response=list[CollectionOut], summary="Collections visible in this mode")
@paginate(LimitOffsetPagination)
def list_collections(
    request: HttpRequest, filters: Query[CollectionFilters]
) -> QuerySet[Collection]:
    return selectors.list_collections(
        mode=request_mode(request),
        only_nsfw=nsfw_only(request),
        tag_ids=filters.tags,
        favorite=filters.favorite,
    )


@router.post("", response={201: CollectionOut, 400: ErrorOut}, summary="Add a collection")
def create_collection(request: HttpRequest, payload: CollectionIn) -> Status[Collection]:
    row = services.create_collection(
        mode=request_mode(request),
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        description=payload.description,
        nsfw=nsfw_only(request),
        rule=payload.rule,
    )
    return Status(201, row)


@router.get("/{entry_id}", response={200: CollectionOut, 404: ErrorOut}, summary="One collection")
def get_collection(request: HttpRequest, entry_id: UUID) -> Collection:
    return selectors.get_collection(entry_id, mode=request_mode(request))


@router.patch(
    "/{entry_id}",
    response={200: CollectionOut, 400: ErrorOut, 404: ErrorOut},
    summary="Edit the description or the conditions",
)
def update_collection(request: HttpRequest, entry_id: UUID, payload: CollectionPatch) -> Collection:
    return services.update_collection(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.model_dump(exclude_unset=True),
    )


@router.get(
    "/{entry_id}/items",
    response={200: list[CollectionItemOut], 404: ErrorOut},
    summary="Visible items in order",
)
def list_items(request: HttpRequest, entry_id: UUID) -> list[selectors.ItemView]:
    return selectors.list_items(entry_id, mode=request_mode(request))


@router.post(
    "/{entry_id}/items",
    response={201: CollectionItemOut, 400: ErrorOut, 404: ErrorOut},
    summary="Add an item to a collection",
)
def add_item(request: HttpRequest, entry_id: UUID, payload: ItemIn) -> Status[selectors.ItemView]:
    mode = request_mode(request)
    item = services.add_item(
        entry_id,
        mode=mode,
        entry_id=payload.entry,
        note=payload.note,
        position=payload.position,
    )
    return Status(201, selectors.view_item(item.pk, mode=mode))


@held_in_router.get(
    "/{entry_id}/collections",
    response={200: list[HeldInOut], 404: ErrorOut},
    summary="The collections that hold an entry",
)
def list_collections_holding(request: HttpRequest, entry_id: UUID) -> list[selectors.HeldIn]:
    return selectors.collections_holding(entry_id, mode=request_mode(request))


@items_router.patch(
    "/{item_id}",
    response={200: CollectionItemOut, 400: ErrorOut, 404: ErrorOut},
    summary="Edit an item's note or order",
)
def update_item(request: HttpRequest, item_id: UUID, payload: ItemPatch) -> selectors.ItemView:
    mode = request_mode(request)
    services.update_item(
        item_id,
        mode=mode,
        changes=payload.model_dump(exclude_unset=True),
    )
    return selectors.view_item(item_id, mode=mode)


@items_router.delete("/{item_id}", response={204: None, 404: ErrorOut}, summary="Remove an item")
def remove_item(request: HttpRequest, item_id: UUID) -> Status[None]:
    services.remove_item(item_id, mode=request_mode(request))
    return Status(204, None)
