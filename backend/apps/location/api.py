"""Places and the official Vietnamese administrative units."""

from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.location import selectors, services
from apps.location.models import Place, Province, Ward
from apps.location.schemas import (
    NearbyIn,
    NearbyOut,
    PlaceFilters,
    PlaceIn,
    PlaceOut,
    PlacePatch,
    UnitOut,
)
from apps.vault import services as vault
from apps.vault.schemas import ErrorOut
from shared.privacy import nsfw_only, request_mode

router = Router(tags=["places"])
provinces_router = Router(tags=["provinces"])
ONE_OF_PLACE_OR_COORDINATES = "Gửi đúng một trong hai: địa điểm (place) hoặc tọa độ (coordinates)."


@router.get("", response=list[PlaceOut], summary="Places visible in this mode")
@paginate(LimitOffsetPagination)
def list_places(request: HttpRequest, filters: Query[PlaceFilters]) -> QuerySet[Place]:
    return selectors.list_places(
        mode=request_mode(request),
        place_type=filters.type,
        status=filters.status,
        province_id=filters.province,
        country_id=filters.country,
        tag_ids=filters.tags,
        favorite=filters.favorite,
    )


@router.post("", response={201: PlaceOut, 400: ErrorOut, 404: ErrorOut}, summary="Add a place")
def create_place(request: HttpRequest, payload: PlaceIn) -> Status[Place]:
    mode = request_mode(request)
    vault.check_nsfw(Place.entry_kind(), mode=mode, nsfw=nsfw_only(request))
    place = services.create_place(
        mode=mode,
        now=vault.clock.now(),
        names=[vault.NewName(name.text, name.language) for name in payload.names],
        fields=payload.model_dump(include=set(services.PLACE_FIELDS), exclude_unset=True),
    )
    return Status(201, place)


# Before "/{entry_id}", which would otherwise take "nearby" for an id. It writes nothing; the
# coordinates come in the body so that they never stand in an address.
@router.post(
    "/nearby",
    response={200: NearbyOut, 400: ErrorOut, 404: ErrorOut, 422: ErrorOut},
    summary="Places near a place or near coordinates",
)
def nearby_places(request: HttpRequest, payload: NearbyIn) -> Status[dict[str, object]]:
    if (payload.place is not None) == bool(payload.coordinates.strip()):
        return Status(422, {"detail": ONE_OF_PLACE_OR_COORDINATES})
    mode = request_mode(request)
    places: list[selectors.NearbyPlace] = []
    same_ward: list[Place] = []
    if payload.place is not None:
        places, same_ward = selectors.around_place(
            selectors.get_place(payload.place, mode=mode),
            mode=mode,
            radius_km=payload.radius_km,
            place_type=payload.place_type,
            status=payload.status,
        )
    elif point := services.parse_coordinates(payload.coordinates):  # not blank, see above
        places = selectors.nearby(
            point,
            mode=mode,
            radius_km=payload.radius_km,
            place_type=payload.place_type,
            status=payload.status,
        )
    rows = [{"place": row.place, "distance_m": int(row.metres + 0.5)} for row in places]
    return Status(200, {"places": rows, "same_ward": same_ward})


@router.get("/{entry_id}", response={200: PlaceOut, 404: ErrorOut}, summary="One place")
def get_place(request: HttpRequest, entry_id: UUID) -> Place:
    return selectors.get_place(entry_id, mode=request_mode(request))


@router.patch(
    "/{entry_id}", response={200: PlaceOut, 400: ErrorOut, 404: ErrorOut}, summary="Edit a place"
)
def update_place(request: HttpRequest, entry_id: UUID, payload: PlacePatch) -> Place:
    return services.update_place(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.model_dump(exclude_unset=True),
    )


@provinces_router.get("", response=list[UnitOut], summary="Open provinces")
def list_provinces(request: HttpRequest) -> QuerySet[Province]:
    return selectors.list_provinces()


@provinces_router.get(
    "/{province_id}/wards", response={200: list[UnitOut], 404: ErrorOut},
    summary="Open wards of a province",
)  # fmt: skip
def province_wards(request: HttpRequest, province_id: UUID) -> QuerySet[Ward]:
    return selectors.province_wards(province_id)
