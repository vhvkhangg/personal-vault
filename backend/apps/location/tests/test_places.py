from datetime import UTC, datetime, timedelta
from decimal import Decimal

import pytest
from django.db import IntegrityError, transaction
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.location import selectors, services
from apps.location.models import Place, Province, Ward
from apps.location.tests.factories import PRIVATE, PUBLIC, T0, country_id, make_place
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import NameLanguage, SyncChange
from shared.ids import new_id

T_VISIT = datetime(2026, 12, 20, 9, 20, tzinfo=UTC)
INVALID_VISIT_DATE_MESSAGE = (
    "Ngày ghi như 12/05/2019, 05/2019 hoặc 2019, từ năm 1900 đến hôm nay; để trống nếu không nhớ."
)


def _make_with_fields(fields: dict[str, object]) -> Place:
    return services.create_place(
        mode=PRIVATE, now=T0, names=[vault.NewName("Phở Gió", NameLanguage.VI)], fields=fields
    )


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("10.7723,106.698", ("10.772300", "106.698000")),
        (" -10.7723   106.698 ", ("-10.772300", "106.698000")),
        (" -89.1234565, -0.0000005 ", ("-89.123457", "-0.000001")),
        ("90, -180", ("90.000000", "-180.000000")),
    ],
)
def test_parse_coordinates_accepts_and_rounds(value: str, expected: tuple[str, str]) -> None:
    pair = services.parse_coordinates(value)
    assert pair is not None
    assert tuple(str(number) for number in pair) == expected


@pytest.mark.parametrize("value", ["", "\t "])
def test_empty_coordinates_clear_the_pair(value: str) -> None:
    assert services.parse_coordinates(value) is None


@pytest.mark.parametrize(
    "value",
    ["10,7723 106,698", "10", "10, abc", "90.0000001, 180", "10, -180.1", "1e1, 2", None],
)
def test_bad_coordinates_give_the_fixed_error(value: object) -> None:
    with pytest.raises(services.InvalidCoordinates) as caught:
        services.parse_coordinates(value)
    assert caught.value.field == "coordinates"


@pytest.mark.django_db
def test_clean_address_text_review_and_country() -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    place = make_place(ward=ward.pk, street=" 12  Hoa Su\u031b\u0303a\n", review=" Hay\r\nTốt ")
    assert place.street == "12 Hoa Sữa"
    assert place.review == "Hay\nTốt"
    assert place.province_id == ward.province_id
    assert str(place.country_id) == country_id("VN")
    assert selectors.address_text(place) == "12 Hoa Sữa, Phường Bến Thành, Thành phố Hồ Chí Minh"
    assert selectors.address_text(make_place()) == ""
    assert selectors.address_text(make_place(province=ward.province_id)) == ward.province.name
    abroad = make_place(country=country_id("JP"), street="1-22-7 Jinnan, Shibuya, Tokyo")
    assert selectors.address_text(abroad) == "1-22-7 Jinnan, Shibuya, Tokyo"
    assert make_place().country_id is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "value", "error_name"),
    [("street", "x" * 201, "StreetTooLong"), ("review", "x" * 20_001, "ReviewTooLong")],
)
def test_clean_text_limits_use_field_errors(field: str, value: str, error_name: str) -> None:
    with pytest.raises(getattr(services, error_name)) as caught:
        _make_with_fields({field: value})
    assert caught.value.field == field


@pytest.mark.django_db
def test_ward_requires_its_province_and_a_vietnamese_address() -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    others = Province.objects.exclude(pk=ward.province_id).first()
    assert others is not None
    with pytest.raises(services.WardNotInProvince) as caught:
        make_place(ward=ward.pk, province=others.pk)
    assert ward.province.name in caught.value.public_message
    for field, key in (("ward", ward.pk), ("province", others.pk)):
        with pytest.raises(services.VietnamOnly):
            _make_with_fields({"country": country_id("JP"), field: key})


@pytest.mark.django_db
@pytest.mark.parametrize("province_selection", ["omitted", "empty", "current", "destination"])
def test_changing_ward_uses_its_province_when_the_selection_agrees(
    province_selection: str,
) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    destination = Ward.objects.get(name="Phường Xuân Hương - Đà Lạt")
    place = make_place(ward=ward.pk)
    changes: dict[str, object] = {"ward": destination.pk}
    if province_selection != "omitted":
        changes["province"] = {
            "empty": None,
            "current": ward.province_id,
            "destination": destination.province_id,
        }[province_selection]

    saved = services.update_place(place.pk, mode=PRIVATE, now=T0, changes=changes)

    assert (saved.ward_id, saved.province_id) == (destination.pk, destination.province_id)


@pytest.mark.django_db
def test_closed_units_are_kept_but_cannot_be_newly_chosen() -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    place = make_place(ward=ward.pk)
    Ward.objects.filter(pk=ward.pk).update(closed=True)
    Province.objects.filter(pk=ward.province_id).update(closed=True)
    with pytest.raises(services.UnitClosed):
        make_place(ward=ward.pk)
    with pytest.raises(services.UnitClosed):
        make_place(province=ward.province_id)
    saved = services.update_place(place.pk, mode=PRIVATE, now=T0, changes={"review": "Hay"})
    assert saved.ward_id == ward.pk
    assert selectors.address_text(saved) == (
        "Phường Bến Thành (đã sáp nhập), Thành phố Hồ Chí Minh (đã sáp nhập)"
    )


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("field", "error_name"),
    [("ward", "WardNotFound"), ("province", "ProvinceNotFound"), ("country", "ReferenceNotFound")],
)
def test_unknown_reference_is_not_found(field: str, error_name: str) -> None:
    with pytest.raises(vault_reads.NotFoundError) as caught:
        _make_with_fields({field: new_id()})
    assert type(caught.value).__name__ == error_name


@pytest.mark.django_db
def test_update_owns_its_fields_and_only_records_real_changes() -> None:
    place = make_place(mode=PUBLIC, coordinates="10.7723,106.698", street="Hoa Sữa")
    before = SyncChange.objects.filter(entity_id=place.pk).count()
    same = services.update_place(place.pk, mode=PUBLIC, now=T0, changes={"street": " Hoa   Sữa "})
    assert same.rev == place.rev
    assert SyncChange.objects.filter(entity_id=place.pk).count() == before
    with pytest.raises(services.InvalidPlace):
        services.update_place(place.pk, mode=PUBLIC, now=T0, changes={"rating": 8})
    edited = services.update_place(place.pk, mode=PUBLIC, now=T0, changes={"coordinates": ""})
    assert edited.latitude is edited.longitude is None
    assert edited.rev != same.rev
    rated = vault.set_rating(place.pk, mode=PUBLIC, now=T0, rating=8)
    assert rated.rating == 8
    assert SyncChange.objects.filter(entity_id=place.pk).count() == before + 2


@pytest.mark.django_db
def test_a_place_cannot_be_nsfw() -> None:
    place = make_place()
    with pytest.raises(vault.KindCannotBeNsfw):
        vault.set_nsfw(place.pk, mode=PRIVATE, nsfw=True, now=T0)
    assert [row.pk for row in selectors.list_places(mode=PUBLIC)] == [place.pk]


@pytest.mark.django_db
def test_hidden_trashed_and_missing_records_refuse_updates() -> None:
    hidden = make_place("Quán CANARY-PRIVATE", nsfw=True)
    trashed = make_place("Quán đã xóa")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    for key in (hidden.pk, trashed.pk, new_id()):
        with pytest.raises(vault_reads.EntryNotFound):
            services.update_place(key, mode=PUBLIC, now=T0, changes={"street": "Đường A"})


@pytest.mark.django_db
def test_database_coordinates_and_ward_checks() -> None:
    place = make_place(ward=Ward.objects.get(name="Phường Bến Thành").pk)
    for changes in (
        {"latitude": Decimal("10")},
        {"latitude": Decimal("91"), "longitude": Decimal("1")},
        {"latitude": Decimal("10"), "longitude": Decimal("-181")},
        {"province": None},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            Place.objects.filter(pk=place.pk).update(**changes)


@pytest.mark.django_db
@settings(max_examples=12, deadline=None)
@given(st.lists(st.sampled_from(["shown", "nsfw", "trash"]), max_size=8))
def test_public_list_is_private_list_with_hidden_places_removed(states: list[str]) -> None:
    with transaction.atomic():
        expected = []
        for position, state in enumerate(states):
            place = make_place(
                f"Synthetic {position} CANARY-PRIVATE" if state == "nsfw" else "Quán",
                now=T0 + timedelta(seconds=position),
                nsfw=state == "nsfw",
                place_type="food",
                status="visited",
            )
            if state == "shown":
                expected.append(place.pk)
            if state == "trash":
                vault.trash_entry(place.pk, mode=PRIVATE, now=T0)
        assert (
            list(
                selectors.list_places(mode=PUBLIC, place_type="food", status="visited").values_list(
                    "pk", flat=True
                )
            )
            == expected[::-1]
        )
        assert list(selectors.list_places(mode=PUBLIC).values_list("pk", flat=True)) == [
            row.pk for row in selectors.list_places(mode=PRIVATE) if row.pk in expected
        ]
        transaction.set_rollback(True)


@pytest.mark.django_db
def test_filter_choices_are_derived_from_visible_places() -> None:
    province = Province.objects.get(name="Tỉnh Lâm Đồng")
    shown = make_place(country=country_id("JP"))
    hidden = make_place(
        "Quán CANARY-PRIVATE", province=province.pk, nsfw=True, place_type="sight", status="want"
    )
    assert not list(selectors.place_provinces(mode=PUBLIC))
    assert [row.pk for row in selectors.place_provinces(mode=PRIVATE)] == [province.pk]
    assert [row.pk for row in selectors.place_countries(mode=PUBLIC)] == [shown.country_id]
    assert {row.pk for row in selectors.place_countries(mode=PRIVATE)} == {
        shown.country_id,
        hidden.country_id,
    }
    assert selectors.place_choices("place_type", mode=PUBLIC) == []
    assert selectors.place_choices("status", mode=PUBLIC) == []


@pytest.mark.django_db
def test_ward_search_keeps_accents_ignores_case_and_respects_position() -> None:
    wards = selectors.ward_rows()
    for term in ("bến thành", "BẾN THÀNH"):
        assert "Phường Bến Thành" in list(
            selectors.search_wards(wards, term).values_list("name", flat=True)
        )
    assert not selectors.search_wards(wards, "ben thanh").exists()
    assert "Phường Xuân Hương - Đà Lạt" in list(
        selectors.search_wards(wards, "đà lạt").values_list("name", flat=True)
    )
    positions = list(selectors.search_wards(wards, "xã").values_list("position", flat=True))
    assert positions
    assert positions == sorted(positions)


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("typed", "expected"),
    [
        ("20/12/2026", "2026-12-20"),
        ("12/2026", "2026-12"),
        ("2026", "2026"),
        ("2026-12-20", "2026-12-20"),
        ("", ""),
    ],
)
def test_last_visited_on_accepts_and_stores_partial_dates(typed: str, expected: str) -> None:
    place = make_place(now=T_VISIT, last_visited_on=typed)
    assert place.last_visited_on == expected


@pytest.mark.django_db
@pytest.mark.parametrize(
    "bad",
    ["31/02/2026", "1899", "21/12/2026", "01/2027", "2027", "hôm qua", 2026, None],
)
def test_last_visited_on_refuses_bad_and_future_values(bad: object) -> None:
    with pytest.raises(services.InvalidVisitDate) as caught:
        make_place(now=T_VISIT, last_visited_on=bad)
    assert caught.value.field == "last_visited_on"
    assert caught.value.public_message == INVALID_VISIT_DATE_MESSAGE


@pytest.mark.django_db
def test_last_visited_on_uses_vietnam_date_at_23_30_utc() -> None:
    # 2026-12-31 23:30 UTC is already 2027-01-01 06:30 in Vietnam.
    late_utc = datetime(2026, 12, 31, 23, 30, tzinfo=UTC)
    for typed, expected in (("01/01/2027", "2027-01-01"), ("01/2027", "2027-01"), ("2027", "2027")):
        place = make_place(now=late_utc, last_visited_on=typed)
        assert place.last_visited_on == expected
    for future in ("02/01/2027", "02/2027", "2028"):
        with pytest.raises(services.InvalidVisitDate) as caught:
            make_place(now=late_utc, last_visited_on=future)
        assert caught.value.public_message == INVALID_VISIT_DATE_MESSAGE


@pytest.mark.django_db
def test_last_visited_on_status_rules_and_no_op_update() -> None:
    # Create: no status or Muốn đến with a date -> Đã đến; Đã đến without a date is fine.
    created_no_status = make_place(now=T_VISIT, last_visited_on="20/12/2026")
    assert (created_no_status.status, created_no_status.last_visited_on) == (
        "visited",
        "2026-12-20",
    )

    created_want = make_place(now=T_VISIT, status="want", last_visited_on="12/2026")
    assert (created_want.status, created_want.last_visited_on) == ("visited", "2026-12")

    visited_no_date = make_place(now=T_VISIT, status="visited")
    assert (visited_no_date.status, visited_no_date.last_visited_on) == ("visited", "")

    # Update: no status or Muốn đến with a new date -> Đã đến, even if Muốn đến is sent too.
    blank = make_place(now=T_VISIT)
    blank = services.update_place(
        blank.pk, mode=PUBLIC, now=T_VISIT, changes={"last_visited_on": "2026"}
    )
    assert (blank.status, blank.last_visited_on) == ("visited", "2026")

    want = make_place(now=T_VISIT, status="want")
    want = services.update_place(
        want.pk, mode=PUBLIC, now=T_VISIT, changes={"status": "want", "last_visited_on": "2026"}
    )
    assert (want.status, want.last_visited_on) == ("visited", "2026")

    # Same date again with Muốn đến -> stays Muốn đến and keeps the date.
    want_again = services.update_place(
        created_no_status.pk,
        mode=PUBLIC,
        now=T_VISIT,
        changes={"status": "want", "last_visited_on": "20/12/2026"},
    )
    assert (want_again.status, want_again.last_visited_on) == ("want", "2026-12-20")

    # Same date typed another way writes nothing (rev and outbox unchanged).
    before_count = SyncChange.objects.filter(entity_id=want_again.pk).count()
    same = services.update_place(
        want_again.pk, mode=PUBLIC, now=T_VISIT, changes={"last_visited_on": "2026-12-20"}
    )
    assert same.rev == want_again.rev
    assert SyncChange.objects.filter(entity_id=want_again.pk).count() == before_count

    # A changed date on a Muốn đến place flips it back to Đã đến even when Muốn đến is sent.
    revisited = services.update_place(
        want_again.pk,
        mode=PUBLIC,
        now=T_VISIT,
        changes={"status": "want", "last_visited_on": "12/2026"},
    )
    assert (revisited.status, revisited.last_visited_on) == ("visited", "2026-12")

    # Emptying the date leaves the status untouched.
    cleared = services.update_place(
        revisited.pk, mode=PUBLIC, now=T_VISIT, changes={"last_visited_on": ""}
    )
    assert (cleared.status, cleared.last_visited_on) == ("visited", "")

    want_with_date = services.update_place(
        blank.pk, mode=PUBLIC, now=T_VISIT, changes={"status": "want"}
    )
    cleared_want = services.update_place(
        want_with_date.pk, mode=PUBLIC, now=T_VISIT, changes={"last_visited_on": ""}
    )
    assert (cleared_want.status, cleared_want.last_visited_on) == ("want", "")
