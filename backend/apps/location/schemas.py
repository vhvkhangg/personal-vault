from typing import Literal
from uuid import UUID

from ninja import Schema
from pydantic import ConfigDict, Field

from apps.location import selectors
from apps.location.displays import format_coordinate, place_price_input
from apps.location.models import Place, PlaceStatus, PlaceType
from apps.vault.schemas import MAX_TAG_FILTER, EntryOut, NameIn


class PlaceFilters(Schema):
    type: PlaceType | Literal[""] | None = None
    status: PlaceStatus | Literal[""] | None = None
    province: UUID | None = None
    country: UUID | None = None
    tags: list[UUID] = Field(default_factory=list, max_length=MAX_TAG_FILTER)
    favorite: bool | None = None


class PlacePatch(Schema):
    model_config = ConfigDict(extra="forbid")

    place_type: PlaceType | Literal[""] = ""
    status: PlaceStatus | Literal[""] = ""
    last_visited_on: str = ""
    street: str = ""
    ward: UUID | None = None
    province: UUID | None = None
    country: UUID | None = None
    coordinates: str = ""
    price: str = ""
    currency: UUID | None = None
    review: str = ""


class PlaceIn(PlacePatch):
    names: list[NameIn] = Field(max_length=20)


class NearbyIn(Schema):
    model_config = ConfigDict(extra="forbid")

    place: UUID | None = None
    coordinates: str = ""
    radius_km: selectors.NearbyRadius = selectors.DEFAULT_RADIUS
    place_type: PlaceType | Literal[""] | None = None
    status: PlaceStatus | Literal[""] | None = None


class UnitRef(Schema):
    id: UUID
    name: str
    closed: bool


class UnitOut(Schema):
    id: UUID
    code: str
    name: str


class PlaceOut(EntryOut):
    place_type: str
    status: str
    last_visited_on: str
    street: str
    ward: UnitRef | None
    province: UnitRef | None
    country: UUID | None
    address: str
    latitude: str | None
    longitude: str | None
    price: str
    currency: UUID | None
    review: str

    @staticmethod
    def resolve_address(place: Place) -> str:
        return selectors.address_text(place)

    @staticmethod
    def resolve_country(place: Place) -> UUID | None:
        return place.country_id

    @staticmethod
    def resolve_latitude(place: Place) -> str | None:
        return None if place.latitude is None else format_coordinate(place.latitude)

    @staticmethod
    def resolve_longitude(place: Place) -> str | None:
        return None if place.longitude is None else format_coordinate(place.longitude)

    @staticmethod
    def resolve_price(place: Place) -> str:
        return place_price_input(place)

    @staticmethod
    def resolve_currency(place: Place) -> UUID | None:
        return place.currency_id


class NearbyPlaceOut(Schema):
    place: PlaceOut
    distance_m: int


class NearbyOut(Schema):
    places: list[NearbyPlaceOut]
    same_ward: list[PlaceOut]
