"""The place editor and the reference catalogue."""

from __future__ import annotations

from typing import TYPE_CHECKING, Any, Literal
from uuid import UUID

from django import forms
from django.contrib import admin
from django.core.exceptions import PermissionDenied
from django.db.models import Model, QuerySet
from django.http import Http404, HttpRequest, HttpResponse, HttpResponseNotAllowed
from django.template.response import TemplateResponse
from django.urls import URLPattern, path, reverse
from django.utils import timezone
from django.utils.html import format_html, format_html_join

from apps.location import selectors, services
from apps.location.displays import (
    coordinates_text,
    format_coordinate,
    place_price_input,
    place_price_text,
)
from apps.location.models import (
    COORDINATES_HELP,
    LAST_VISITED_HELP,
    PRICE_HELP,
    STREET_HELP,
    VIETNAM_CODE,
    VND_CODE,
    Place,
    PlaceStatus,
    PlaceType,
    Province,
    Ward,
)
from apps.media import selectors as media_reads
from apps.media import services as media
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import EntryAdminMixin, TagFilter, TaggedEntryForm, api_address
from apps.vault.models import RATING_MAX, RATING_MESSAGE, RATING_MIN, Entry, NameLanguage
from shared import partial_date
from shared.clock import local_text
from shared.geo import distance_text
from shared.privacy import PrivacyMode, request_mode

if TYPE_CHECKING:
    AdminBase = admin.ModelAdmin[Place]
    UnitAdminBase = admin.ModelAdmin[Any]
else:
    AdminBase = UnitAdminBase = admin.ModelAdmin

FORM_FIELDS = (
    "name", "place_type", "status", "last_visited_on", "street", "ward", "province", "country",
    "coordinates", "price", "currency", "rating", "review", "tags", "favorite",
)  # fmt: skip
PHOTOS_ATTR = "pv_location_photos"
RATING_ERRORS = dict.fromkeys(("invalid", "min_value", "max_value"), RATING_MESSAGE)


class PlaceForm(TaggedEntryForm):
    last_visited_on = forms.CharField(
        label="Ghé gần nhất",
        required=False,
        help_text=LAST_VISITED_HELP,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    street = forms.CharField(label="Số nhà, đường", required=False, help_text=STREET_HELP)
    coordinates = forms.CharField(label="Tọa độ", required=False, help_text=COORDINATES_HELP)
    price = forms.CharField(
        label="Giá",
        required=False,
        help_text=PRICE_HELP,
        widget=forms.TextInput(attrs={"autocomplete": "off"}),
    )
    rating = forms.IntegerField(
        label="Điểm", required=False, min_value=RATING_MIN, max_value=RATING_MAX,
        error_messages=RATING_ERRORS, help_text="Chấm sau khi đã đến. Để trống nếu chưa.",
    )  # fmt: skip

    class Meta:
        model = Place
        fields = FORM_FIELDS
        widgets = {"review": forms.Textarea(attrs={"rows": 10})}

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        place = self.instance
        if "name" in self.fields:
            self.fields["name"].label = "Tên"
            self.fields[
                "name"
            ].help_text = "Ví dụ: Phở Gió. Hai địa điểm trùng tên (như hai chi nhánh) vẫn lưu được."
        ward = self.fields.get("ward")
        if isinstance(ward, forms.ModelChoiceField):
            ward.queryset = selectors.ward_choices(place.ward_id)
        province = self.fields.get("province")
        if isinstance(province, forms.ModelChoiceField):
            province.queryset = selectors.province_choices(place.province_id)
        country_field = self.fields.get("country")
        if isinstance(country_field, forms.ModelChoiceField):
            countries = selectors.countries(mode=self.mode)
            country_field.choices = [
                ("", "---------"), *((country.pk, country.name_vi) for country in countries),
            ]  # fmt: skip
            if place._state.adding:
                self.initial["country"] = next(
                    (country.pk for country in countries if country.code == VIETNAM_CODE), None
                )
        currency_field = self.fields.get("currency")
        if isinstance(currency_field, forms.ModelChoiceField):
            currencies = selectors.currencies(mode=self.mode)
            currency_field.choices = [
                ("", "---------"),
                *(
                    (currency.pk, f"{currency.code} · {currency.name_vi}")
                    for currency in currencies
                ),
            ]
            if place._state.adding or place.currency_id is None:
                self.initial["currency"] = next(
                    (currency.pk for currency in currencies if currency.code == VND_CODE), None
                )
        self.initial["last_visited_on"] = partial_date.show(place.last_visited_on)
        self.initial["coordinates"] = coordinates_text(place)
        self.initial["price"] = place_price_input(place)

    def place_fields(self) -> dict[str, object]:
        data = self.cleaned_data
        values = {field: data[field] for field in services.PLACE_FIELDS if field in data}
        for field in ("ward", "province", "country", "currency"):
            if field in values and data[field] is not None:
                values[field] = data[field].pk
        if not self.instance._state.adding and "price" not in self.changed_data:
            values.pop("price", None)
        return values

    def _get_validation_exclusions(self) -> set[str]:
        # Django's FK model validation reapplies the open-only limit even after the form
        # accepts the current closed ward. The service validates both cases on every write.
        # The protected hook exists at runtime but is absent from django-stubs.
        excluded: set[str] = super()._get_validation_exclusions()  # type: ignore[misc]
        return excluded | {"ward"}

    def _describe_closed_choices(self) -> None:
        for field, lookup in (("ward", selectors.get_ward), ("province", selectors.get_province)):
            if not self.has_error(field, "invalid_choice"):
                continue
            try:
                unit = lookup(UUID(self[field].data))
            except ValueError, vault_reads.NotFoundError:
                continue
            if unit.closed:
                del self.errors[field]
                self.add_error(field, services.UnitClosed.public_message)

    def clean(self) -> dict[str, Any]:
        data = super().clean() or self.cleaned_data
        self._describe_closed_choices()
        if any(self.has_error(field) for field in services.PLACE_FIELDS):
            return data
        current = None if self.instance._state.adding else self.instance
        try:
            cleaned = services.clean_place_fields(
                self.place_fields(), mode=self.mode, now=vault.clock.now(), current=current
            )
        except vault_reads.VaultError as error:
            self.add_error(getattr(error, "field", None), error.public_message)
        else:
            # Store short ISO dates so the model's `PartialDateField` validator accepts them.
            data.update(
                last_visited_on=cleaned["last_visited_on"],
                street=cleaned["street"],
                review=cleaned["review"],
            )
        return data

    def _post_clean(self) -> None:
        if self.errors:
            return
        super()._post_clean()  # type: ignore[misc]  # django-stubs omits BaseModelForm._post_clean


class _PlaceFilter(admin.SimpleListFilter):
    def has_output(self) -> bool:
        # Keep an explicitly selected value active even when no visible place offers choices.
        return self.value() is not None or super().has_output()


class PlaceChoiceFilter(_PlaceFilter):
    parameter_name: Literal["place_type", "status"]

    def lookups(self, request: HttpRequest, model_admin: AdminBase) -> list[tuple[str, str]]:
        return selectors.place_choices(self.parameter_name, mode=request_mode(request))

    def queryset(self, request: HttpRequest, queryset: QuerySet[Place]) -> QuerySet[Place]:
        selected = self.value()
        return queryset if selected is None else queryset.filter(**{self.parameter_name: selected})


class TypeFilter(PlaceChoiceFilter):
    title = "loại"
    parameter_name = "place_type"


class StatusFilter(PlaceChoiceFilter):
    title = "trạng thái"
    parameter_name = "status"


class ProvinceFilter(_PlaceFilter):
    title = "tỉnh/thành"
    parameter_name = "province"

    def lookups(self, request: HttpRequest, model_admin: AdminBase) -> list[tuple[str, str]]:
        return [
            (str(row.pk), str(row)) for row in selectors.place_provinces(mode=request_mode(request))
        ]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Place]) -> QuerySet[Place]:
        return _filter_uuid(queryset, "province_id", self.value())


class CountryFilter(_PlaceFilter):
    title = "quốc gia"
    parameter_name = "country"

    def lookups(self, request: HttpRequest, model_admin: AdminBase) -> list[tuple[str, str]]:
        return [
            (str(row.pk), row.name_vi)
            for row in selectors.place_countries(mode=request_mode(request))
        ]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Place]) -> QuerySet[Place]:
        return _filter_uuid(queryset, "country_id", self.value())


class PriceFilter(_PlaceFilter):
    title = "giá"
    parameter_name = "price"

    def lookups(self, request: HttpRequest, model_admin: AdminBase) -> list[tuple[str, str]]:
        return selectors.place_price_ranges(mode=request_mode(request))

    def queryset(self, request: HttpRequest, queryset: QuerySet[Place]) -> QuerySet[Place]:
        return selectors.filter_price_range(queryset, self.value(), mode=request_mode(request))


def _filter_uuid[M: Model](rows: QuerySet[M], field: str, value: str | None) -> QuerySet[M]:
    if value is None:
        return rows
    try:
        return rows.filter(**{field: UUID(value)})
    except ValueError:
        return rows.none()


def _place_in_address(value: str, *, mode: PrivacyMode) -> Place:
    """The place an address names by id; unknown, hidden and trashed are all 404."""
    try:
        return selectors.get_place(UUID(value), mode=mode)
    except ValueError, vault_reads.NotFoundError:
        raise Http404 from None


@admin.register(Place)
class PlaceAdmin(EntryAdminMixin, AdminBase):
    form = PlaceForm
    list_display = (
        "title",
        "type_label",
        "status_label",
        "last_visited",
        "address",
        "rating_display",
        "price_display",
        "star",
        "updated",
    )
    list_filter = (
        TypeFilter,
        StatusFilter,
        PriceFilter,
        ProvinceFilter,
        CountryFilter,
        TagFilter,
        "favorite",
    )
    autocomplete_fields = ("ward",)
    readonly_fields = ("map_link", "photos")
    change_list_template = "location/place_change_list.html"  # the button "Gần một chỗ"

    def get_urls(self) -> list[URLPattern]:
        nearby = path(
            "nearby/", self.admin_site.admin_view(self.nearby_view), name="location_place_nearby"
        )
        return [nearby, *super().get_urls()]

    def nearby_view(self, request: HttpRequest) -> HttpResponse:
        """ "Gần đây": from a place (GET, its id in the address) or from typed coordinates,
        which come in a POST body so that they never stand in an address or a log."""
        if request.method not in ("GET", "POST"):
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        refused = self.keep_page_mode(request)
        if refused is not None:
            return refused
        mode = request_mode(request)
        data = request.POST if request.method == "POST" else request.GET
        radius = next(
            (value for value in selectors.NearbyRadius if str(value.value) == data.get("radius")),
            selectors.DEFAULT_RADIUS,
        )
        place_type = data.get("type") if data.get("type") in PlaceType.values else None
        status = data.get("status") if data.get("status") in PlaceStatus.values else None

        source: Place | None = None
        found: list[selectors.NearbyPlace] | None = None  # None: nothing was measured
        same_ward: list[Place] = []
        refusal = ""
        if request.method == "POST":
            try:
                point = services.parse_coordinates(data.get("coordinates", ""))
            except vault_reads.VaultError as error:
                refusal = error.public_message
            else:
                if point is None:
                    refusal = services.InvalidCoordinates.public_message
                else:
                    found = selectors.nearby(
                        point, mode=mode, radius_km=radius, place_type=place_type, status=status
                    )
        elif "place" in data:
            source = _place_in_address(data["place"], mode=mode)
            near, same_ward = selectors.around_place(
                source, mode=mode, radius_km=radius, place_type=place_type, status=status
            )
            if source.latitude is not None:
                found = near

        context = {
            **self.admin_site.each_context(request),
            "title": "Gần đây",
            "answers_get": True,  # "Mở NSFW" leads back here after a POST too
            "source": source and self._nearby_row(source),
            "rows": None
            if found is None
            else [self._nearby_row(row.place, metres=row.metres) for row in found],
            "same_ward": [self._nearby_row(place) for place in same_ward],
            "refusal": refusal,
            "typed": data.get("coordinates", "") if request.method == "POST" else "",
            "coordinates_help": COORDINATES_HELP,
            "radius": radius.value,
            "radius_choices": [value.value for value in selectors.NearbyRadius],
            "place_type": place_type,
            "type_choices": PlaceType.choices,
            "status": status,
            "status_choices": PlaceStatus.choices,
        }
        return TemplateResponse(request, "location/nearby.html", context)

    def _nearby_row(self, place: Place, *, metres: float | None = None) -> dict[str, object]:
        return {
            "id": place.pk,
            "url": reverse("admin:location_place_change", args=[place.pk]),
            "name": self.primary_name(place),
            "type": self.type_label(place),
            "distance": "" if metres is None else distance_text(metres),
            "rating": place.rating,
            "price": self.price_display(place),
            "status": self.status_label(place),
        }

    def get_queryset(self, request: HttpRequest) -> QuerySet[Place]:
        return selectors.list_places(mode=request_mode(request))

    def get_fields(self, request: HttpRequest, obj: Place | None = None) -> tuple[str, ...]:
        if obj is None:
            return FORM_FIELDS
        fields = list(FORM_FIELDS)
        fields.insert(fields.index("coordinates") + 1, "map_link")
        return (*fields, "photos")

    def get_object(
        self, request: HttpRequest, object_id: str, from_field: str | None = None
    ) -> Place | None:
        place = super().get_object(request, object_id, from_field)
        if place is not None:
            mode = request_mode(request)
            photos = [
                (picture, api_address("media_small", picture.pk, mode=mode))
                for picture in media_reads.list_media(place.pk, mode=mode)
            ]
            setattr(place, PHOTOS_ATTR, photos)
        return place

    @admin.display(description="Tên")
    def title(self, obj: Place) -> str:
        return self.primary_name(obj)

    @admin.display(description="Loại", empty_value="—")
    def type_label(self, obj: Place) -> str | None:
        return obj.get_place_type_display() or None

    @admin.display(description="Trạng thái", empty_value="—")
    def status_label(self, obj: Place) -> str | None:
        return obj.get_status_display() or None

    @admin.display(description="Ghé gần nhất", empty_value="—")
    def last_visited(self, obj: Place) -> str | None:
        return partial_date.show(obj.last_visited_on) or None

    @admin.display(description="Địa chỉ", empty_value="—")
    def address(self, obj: Place) -> str | None:
        address = selectors.address_text(obj)
        return f"{address[:60]}…" if len(address) > 60 else address or None

    @admin.display(description="Điểm", empty_value="—")
    def rating_display(self, obj: Place) -> int | None:
        return obj.rating

    @admin.display(description="Giá", empty_value="—")
    def price_display(self, obj: Place) -> str | None:
        return place_price_text(obj) or None

    @admin.display(description="Cập nhật")
    def updated(self, obj: Place) -> str:
        return local_text(obj.updated_at, zone=timezone.get_current_timezone())

    @admin.display(description="Bản đồ")
    def map_link(self, obj: Place) -> str:
        nearby = format_html(
            '<a href="{}?place={}">Có gì gần đây</a>',
            reverse("admin:location_place_nearby"),
            obj.pk,
        )
        if obj.latitude is None or obj.longitude is None:
            return nearby
        point = f"{format_coordinate(obj.latitude)}%2C{format_coordinate(obj.longitude)}"
        url = f"https://www.google.com/maps/search/?api=1&query={point}"
        return format_html(
            '<a href="{}" target="_blank" rel="noopener noreferrer">Mở trên Google Maps</a> · {}',
            url,
            nearby,
        )

    @admin.display(description="Ảnh")
    def photos(self, obj: Place) -> str:
        items = []
        for picture, address in getattr(obj, PHOTOS_ATTR, ()):
            image = media.picture_problem(picture) or format_html(
                '<img src="{}" width="80" alt="{}">', address, picture.caption
            )
            caption = (
                format_html("<figcaption>{}</figcaption>", picture.caption)
                if picture.caption
                else ""
            )
            items.append((image, caption))
        thumbnails = format_html_join(
            "",
            '<figure style="display: inline-block; vertical-align: top; max-width: 10rem; '
            'margin: 0 .5rem .5rem 0;">{}{}</figure>',
            items,
        )
        add = reverse("admin:media_media_add") + f"?entry={obj.pk}"
        return format_html('{}<p><a href="{}">Thêm ảnh</a></p>', thumbnails or "Chưa có ảnh.", add)

    def update_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Place:
        return services.update_place(
            obj.pk, mode=mode, now=vault.clock.now(), changes=form.place_fields()
        )

    def create_from_form(
        self, request: HttpRequest, obj: Entry, form: Any, *, mode: PrivacyMode
    ) -> Place:
        data = form.cleaned_data
        return services.create_place(
            mode=mode,
            now=vault.clock.now(),
            names=[vault.NewName(data["name"], NameLanguage.VI)],
            fields=form.place_fields(),
        )


class ReadOnlyUnitAdmin(UnitAdminBase):
    ordering = ("position",)

    def has_add_permission(self, request: HttpRequest) -> bool:
        return False

    def has_change_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False

    def has_delete_permission(self, request: HttpRequest, obj: Any = None) -> bool:
        return False


@admin.register(Province)
class ProvinceAdmin(ReadOnlyUnitAdmin):
    fields = list_display = ("code", "name", "closed")
    search_fields = ("name",)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Province]:
        return selectors.province_rows()

    def get_search_results(
        self, request: HttpRequest, queryset: QuerySet[Province], search_term: str
    ) -> tuple[QuerySet[Province], bool]:
        return selectors.search_provinces(queryset, search_term), False


class WardProvinceFilter(admin.SimpleListFilter):
    title = "tỉnh/thành"
    parameter_name = "province"

    def lookups(self, request: HttpRequest, model_admin: UnitAdminBase) -> list[tuple[str, str]]:
        return [(str(row.pk), str(row)) for row in selectors.province_rows()]

    def queryset(self, request: HttpRequest, queryset: QuerySet[Ward]) -> QuerySet[Ward]:
        return _filter_uuid(queryset, "province_id", self.value())


@admin.register(Ward)
class WardAdmin(ReadOnlyUnitAdmin):
    fields = list_display = ("code", "name", "province", "closed")
    search_fields = ("normalized",)
    list_filter = (WardProvinceFilter,)

    def get_queryset(self, request: HttpRequest) -> QuerySet[Ward]:
        return selectors.ward_rows()

    def get_search_results(
        self, request: HttpRequest, queryset: QuerySet[Ward], search_term: str
    ) -> tuple[QuerySet[Ward], bool]:
        return selectors.search_wards(queryset, search_term), False
