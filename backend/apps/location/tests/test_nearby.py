"""What is near a place or typed coordinates: the selectors, the page and the API."""

import logging
import re
from typing import Any
from urllib.parse import unquote_plus
from uuid import UUID

import pytest
from django.db import transaction
from django.test import Client
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.location import selectors
from apps.location.models import Place, Ward
from apps.location.tests.factories import PRIVATE, PUBLIC, T0, make_place
from apps.users.models import User
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.geo import distance_m
from shared.ids import new_id
from tests.helpers import assert_pin_page, make_owner_client, unlock

LIST = "/admin/location/place/"
PAGE = f"{LIST}nearby/"
API = "/api/places/nearby"
JSON = "application/json"
NO_COORDINATES = (
    "Địa điểm này chưa có tọa độ nên chưa đo được khoảng cách. Điền ô Tọa độ rồi thử lại."
)
NOTHING_WITHIN_3 = "Không có địa điểm nào của bạn trong vòng 3 km. Thử chọn xa hơn."
STRAIGHT_LINE = "Khoảng cách tính theo đường chim bay."
SAME_WARD = "Cùng phường/xã, chưa có tọa độ"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def _at(name: str, latitude: float, longitude: float = 106.0, **fields: Any) -> Place:
    return make_place(name, coordinates=f"{latitude:.6f}, {longitude:.6f}", **fields)


def _near(latitude: float = 10.0, longitude: float = 106.0, **options: Any) -> list[UUID]:
    options.setdefault("radius_km", 3)
    found = selectors.nearby((latitude, longitude), mode=PUBLIC, **options)
    return [row.place.pk for row in found]


def _ward() -> Ward:
    return Ward.objects.get(name="Phường Bến Thành")


# --- selectors ---------------------------------------------------------------------------


def test_the_radius_takes_its_edge_and_nothing_beyond() -> None:
    inside = _at("Trong", 10.008993)  # 999,98 m
    _at("Ngoài", 10.008994)  # 1 000,09 m
    assert _near(radius_km=1) == [inside.pk]
    assert selectors.NearbyRadius.KM_3 == selectors.DEFAULT_RADIUS
    assert [int(radius) for radius in selectors.NearbyRadius] == [1, 3, 5, 10, 30]


def test_nearest_first_then_name_in_vietnamese_order_then_id() -> None:
    far = _at("A xa", 10.002)
    frog = _at("Ếch đồng", 10.001)
    tofu = _at("Đậu hũ", 10.001)
    goat = _at("Dê quê", 10.001)
    first_twin = _at("Ếch đồng", 10.001)
    assert _near() == [goat.pk, tofu.pk, frog.pk, first_twin.pk, far.pk]
    found = selectors.nearby((10.0, 106.0), mode=PUBLIC, radius_km=3)
    assert found[-1].metres == pytest.approx(222.39, abs=0.1)


def test_only_the_first_hundred() -> None:
    for number in range(100):
        _at(f"Quán {number}", 10.001)
    farthest = _at("A xa nhất", 10.002)
    found = _near()
    assert len(found) == 100
    assert farthest.pk not in found


def test_type_status_exclude_trash_and_places_without_coordinates() -> None:
    food = _at("Phở Gió", 10.001, place_type="food", status="visited")
    drink = _at("Cà phê Mộc", 10.002, place_type="drink", status="want")
    trashed = _at("Quán xóa", 10.001)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    make_place("Chưa có tọa độ")
    assert _near() == [food.pk, drink.pk]
    assert _near(place_type="drink") == [drink.pk]
    assert _near(status="visited") == [food.pk]
    assert _near(place_type="drink", status="visited") == []
    assert _near(exclude=food.pk) == [drink.pk]


def test_a_hidden_place_is_near_only_with_the_pin() -> None:
    hidden = _at("Nhà CANARY-PRIVATE", 10.001, nsfw=True)
    assert _near() == []
    found = selectors.nearby((10.0, 106.0), mode=PRIVATE, radius_km=3)
    assert [row.place.pk for row in found] == [hidden.pk]


_CENTRE_LATITUDES = st.one_of(
    st.floats(-90, 90), st.floats(89.6, 90), st.floats(-90, -89.6), st.floats(-0.2, 0.2)
)
_CENTRE_LONGITUDES = st.one_of(st.floats(179.6, 180), st.floats(-180, -179.6), st.floats(-180, 180))
_OFFSETS = st.lists(
    st.tuples(st.floats(-0.3, 0.3), st.one_of(st.floats(-0.6, 0.6), st.floats(-180, 180))),
    min_size=1,
    max_size=6,
)


@settings(max_examples=60, deadline=None)
@given(_CENTRE_LATITUDES, _CENTRE_LONGITUDES, _OFFSETS)
def test_the_first_rough_box_loses_no_place(
    latitude: float, longitude: float, offsets: list[tuple[float, float]]
) -> None:
    with transaction.atomic():
        places = []
        for up, across in offsets:
            place_latitude = max(-90.0, min(90.0, latitude + up))
            place_longitude = (longitude + across + 180) % 360 - 180
            places.append(_at("Điểm thử", place_latitude, place_longitude))
        plain = set()
        for place in places:
            assert place.latitude is not None
            assert place.longitude is not None
            if distance_m((latitude, longitude), (place.latitude, place.longitude)) <= 30_000:
                plain.add(place.pk)
        assert set(_near(latitude, longitude, radius_km=30)) == plain
        transaction.set_rollback(True)


@pytest.mark.parametrize(
    ("centre", "place"),
    [
        ((0.0, 179.95), (0.0, -179.95)),
        ((0.0, -179.95), (0.0, 180.0)),
        ((89.9, 0.0), (89.9, 180.0)),
        ((-89.9, 10.0), (-89.95, -170.0)),
        ((60.0, 106.0), (60.0, 106.53)),  # a degree of longitude is short up north
    ],
)
def test_near_across_180_and_the_poles(
    centre: tuple[float, float], place: tuple[float, float]
) -> None:
    assert _near(*centre, radius_km=30) == []
    saved = _at("Bên kia", *place)
    assert _near(*centre, radius_km=30) == [saved.pk]


def test_same_ward_without_coordinates_is_by_name_without_the_place_itself() -> None:
    ward = _ward().pk
    start = make_place("Phở Gió", ward=ward, place_type="food")
    frog = make_place("Ếch đồng", ward=ward, place_type="food", status="visited")
    goat = make_place("Dê quê", ward=ward, place_type="drink", status="want")
    _at("Có tọa độ", 10.001, ward=ward)
    make_place("Không phường")
    trashed = make_place("Quán xóa", ward=ward)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    make_place("Nhà CANARY-PRIVATE", ward=ward, nsfw=True)

    def names(**options: Any) -> list[str]:
        options = {"place_type": None, "status": None, **options}
        rows = selectors.same_ward_without_coordinates(start, mode=PUBLIC, **options)
        return [row.pk for row in rows]

    assert names() == [goat.pk, frog.pk]
    assert names(place_type="food") == [frog.pk]
    assert names(status="want") == [goat.pk]
    without_ward = make_place("Không phường 2")
    assert (
        selectors.same_ward_without_coordinates(
            without_ward, mode=PUBLIC, place_type=None, status=None
        )
        == []
    )


def test_the_ward_list_stops_at_a_hundred() -> None:
    ward = _ward().pk
    start = make_place("Phở Gió", ward=ward)
    for number in range(101):
        make_place(f"Quán {number}", ward=ward)
    rows = selectors.same_ward_without_coordinates(start, mode=PUBLIC, place_type=None, status=None)
    assert len(rows) == 100


# --- the page ----------------------------------------------------------------------------


def _link(place: Place) -> str:
    return f'href="{LIST}{place.pk}/change/"'


def test_from_a_place_the_page_lists_the_others_nearest_first(owner: Client) -> None:
    ward = _ward().pk
    start = _at("Phở Gió", 10.0, ward=ward)
    far = _at("Chợ Hoa", 10.0216, place_type="shopping")
    near = _at("Cà phê Mộc", 10.00315, place_type="drink", status="visited", price="35.000-50.000")
    vault.set_rating(near.pk, mode=PUBLIC, rating=8, now=T0)
    unplaced = make_place("Quán Chưa Đo", ward=ward)
    response = owner.get(PAGE, {"place": str(start.pk)})
    assert response.status_code == 200
    html = response.content.decode()
    assert "<title>Personal Vault</title>" in html  # no name in the browser's history
    assert re.search(r"<h1>\s*Gần đây\s*</h1>", html)
    assert "Phở Gió" in html
    for text in (
        "Tên", "Loại", "Khoảng cách", "Điểm", "Giá", "Trạng thái", "Quán nước", "350 m", "2,4 km",
        "35.000 \u2013 50.000 VND", "Đã đến", "Cà phê Mộc", "Quán Chưa Đo",
    ):  # fmt: skip
        assert text in html
    assert re.search(r">\s*8\s*</td>", html)
    assert html.index(_link(near)) < html.index(_link(far)) < html.index(STRAIGHT_LINE)
    assert html.index(STRAIGHT_LINE) < html.index(SAME_WARD) < html.index(_link(unplaced))
    assert 'name="coordinates"' not in html
    assert f'name="place" value="{start.pk}"' in html
    assert re.search(r'<option value="3" selected>', html)


def test_the_choices_of_the_address_narrow_the_list_and_unknown_ones_do_not(
    owner: Client,
) -> None:
    start = _at("Phở Gió", 10.0)
    drink = _at("Cà phê Mộc", 10.001, place_type="drink", status="want")
    food = _at("Bún Sen", 10.04, place_type="food", status="visited")  # 4,4 km
    chosen = owner.get(
        PAGE, {"place": str(start.pk), "radius": "5", "type": "food", "status": "visited"}
    ).content.decode()
    assert _link(food) in chosen
    assert _link(drink) not in chosen
    for value in ("5", "food", "visited"):
        assert f'<option value="{value}" selected>' in chosen
    unknown = owner.get(
        PAGE, {"place": str(start.pk), "radius": "7", "type": "palace", "status": "gone"}
    )
    assert unknown.status_code == 200
    html = unknown.content.decode()
    assert '<option value="3" selected>' in html
    assert _link(drink) in html
    assert _link(food) not in html


def test_an_empty_list_says_so_and_has_no_ward_list(owner: Client) -> None:
    start = _at("Phở Gió", 10.0)
    html = owner.get(PAGE, {"place": str(start.pk)}).content.decode()
    assert NOTHING_WITHIN_3 in html
    assert STRAIGHT_LINE not in html
    assert SAME_WARD not in html
    assert NO_COORDINATES not in html


@pytest.mark.parametrize("has_ward", [False, True])
def test_a_place_without_coordinates_says_so_and_still_lists_its_ward(
    owner: Client, has_ward: bool
) -> None:
    ward = _ward().pk if has_ward else None
    start = make_place("Phở Gió", ward=ward)
    other = make_place("Cà phê Mộc", ward=ward)
    html = owner.get(PAGE, {"place": str(start.pk)}).content.decode()
    assert NO_COORDINATES in html
    assert "Không có địa điểm nào" not in html
    assert (SAME_WARD in html) is has_ward
    assert (_link(other) in html) is has_ward


@pytest.mark.parametrize(
    "typed",
    [
        "10.000000, 106.000000",
        "https://maps.google.com/?q=10.000000,106.000000",
    ],
)
def test_typed_coordinates_are_posted_and_stay_out_of_addresses_and_logs(
    owner: Client, typed: str, caplog: pytest.LogCaptureFixture
) -> None:
    caplog.set_level(logging.DEBUG)
    near = _at("Cà phê Mộc", 10.001)
    empty = owner.get(PAGE)
    assert empty.status_code == 200
    blank = empty.content.decode()
    assert re.search(r'<form method="post"', blank)
    assert 'name="coordinates"' in blank
    assert 'name="pv_mode" value="PUBLIC"' in blank
    assert "Dán cả link dài của Google Maps cũng được." in blank
    assert _link(near) not in blank
    assert "Không có địa điểm nào" not in blank

    response = owner.post(PAGE, {"coordinates": typed, "radius": "1", "pv_mode": "PUBLIC"})
    assert response.status_code == 200
    assert not response.has_header("Location")
    html = response.content.decode()
    assert _link(near) in html
    assert "110 m" in html
    assert STRAIGHT_LINE in html
    assert f'value="{typed}"' in html
    assert '<option value="1" selected>' in html
    assert SAME_WARD not in html
    addresses = re.findall(r'(?:href|action|src)="([^"]*)"', html)
    assert addresses
    assert not [address for address in addresses if "106.0" in unquote_plus(address)]
    assert "106.0" not in caplog.text


@pytest.mark.parametrize(
    ("typed", "message"),
    [
        ("không phải số", "Tọa độ là vĩ độ, kinh độ dạng số thập phân"),
        ("", "Tọa độ là vĩ độ, kinh độ dạng số thập phân"),
        ("https://maps.app.goo.gl/AbCd", "Link này không chứa tọa độ."),
    ],
)
def test_typed_text_that_is_no_point_keeps_the_box_and_says_why(
    owner: Client, typed: str, message: str
) -> None:
    near = _at("Cà phê Mộc", 10.001)
    response = owner.post(PAGE, {"coordinates": typed, "pv_mode": "PUBLIC"})
    assert response.status_code == 200
    html = response.content.decode()
    assert message in html
    assert f'value="{typed}"' in html
    assert _link(near) not in html
    assert "Không có địa điểm nào" not in html


def test_nothing_near_typed_coordinates(owner: Client) -> None:
    html = owner.post(PAGE, {"coordinates": "10, 106", "pv_mode": "PUBLIC"}).content.decode()
    assert NOTHING_WITHIN_3 in html


def test_names_are_escaped(owner: Client) -> None:
    ward = _ward().pk
    start = _at("<i>Gốc</i>", 10.0, ward=ward)
    _at("<b>Quán</b>", 10.001)
    make_place("<u>Chưa đo</u>", ward=ward)
    html = owner.get(PAGE, {"place": str(start.pk)}).content.decode()
    for name in ("<i>Gốc", "<b>Quán", "<u>Chưa"):
        assert name not in html
        assert name.replace("<", "&lt;").replace(">", "&gt;") in html


@pytest.mark.parametrize("kind", ["unknown", "text", "hidden", "trashed"])
def test_an_unknown_or_hidden_place_is_not_found(owner: Client, kind: str) -> None:
    hidden = _at("Nhà CANARY-PRIVATE", 10.0, nsfw=True)
    trashed = _at("Quán xóa", 10.0)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    value = {"unknown": new_id(), "text": "abc", "hidden": hidden.pk, "trashed": trashed.pk}[kind]
    assert owner.get(PAGE, {"place": str(value)}).status_code == 404


def test_the_page_needs_permission_to_view_places() -> None:
    client = Client()
    client.force_login(User.objects.create_user(username="synthetic", is_staff=True))
    assert client.get(PAGE).status_code == 403


def test_a_form_made_with_the_pin_is_not_read_once_it_ended(owner: Client) -> None:
    response = owner.post(PAGE, {"coordinates": "10, 106", "pv_mode": "PRIVATE"})
    assert_pin_page(response, back_to=PAGE)


def test_the_place_page_and_the_list_lead_to_the_page(owner: Client) -> None:
    placed = _at("Phở Gió", 10.0)
    unplaced = make_place("Cà phê Mộc")
    for place, has_map in ((placed, True), (unplaced, False)):
        html = owner.get(f"{LIST}{place.pk}/change/").content.decode()
        assert f'<a href="{PAGE}?place={place.pk}">Có gì gần đây</a>' in html
        assert ("Mở trên Google Maps" in html) is has_map
    assert "Có gì gần đây" not in owner.get(f"{LIST}add/").content.decode()
    assert f'<a href="{PAGE}">Gần một chỗ</a>' in owner.get(LIST).content.decode()


# --- the API -----------------------------------------------------------------------------


def _ask(client: Client, payload: dict[str, object], url: str = API) -> Any:
    return client.post(url, payload, content_type=JSON)


def test_api_from_a_place_and_from_coordinates(owner: Client) -> None:
    ward = _ward().pk
    start = _at("Phở Gió", 10.0, ward=ward)
    near = _at("Cà phê Mộc", 10.00315, place_type="drink", status="visited")
    far = _at("Chợ Hoa", 10.04)  # 4,4 km
    unplaced = make_place("Quán Chưa Đo", ward=ward)
    changes = SyncChange.objects.count()

    answer = _ask(owner, {"place": str(start.pk)})
    assert answer.status_code == 200
    body = answer.json()
    assert [(row["place"]["id"], row["distance_m"]) for row in body["places"]] == [
        (str(near.pk), 350)
    ]
    assert isinstance(body["places"][0]["distance_m"], int)
    assert body["places"][0]["place"]["name"] == "Cà phê Mộc"
    assert [row["id"] for row in body["same_ward"]] == [str(unplaced.pk)]

    wider = _ask(owner, {"place": str(start.pk), "radius_km": 5}).json()
    assert [row["place"]["id"] for row in wider["places"]] == [str(near.pk), str(far.pk)]
    drinks = _ask(owner, {"place": str(start.pk), "radius_km": 5, "place_type": "drink"}).json()
    assert [row["place"]["id"] for row in drinks["places"]] == [str(near.pk)]
    assert drinks["same_ward"] == []

    for coordinates in ("10, 106", "https://maps.google.com/?q=10.0,106.0"):
        typed = _ask(owner, {"coordinates": coordinates, "status": "visited"}).json()
        assert [row["place"]["id"] for row in typed["places"]] == [str(near.pk)]
        assert typed["same_ward"] == []
    assert SyncChange.objects.count() == changes


def test_api_from_a_place_without_coordinates_answers_its_ward(owner: Client) -> None:
    ward = _ward().pk
    start = make_place("Phở Gió", ward=ward)
    other = make_place("Cà phê Mộc", ward=ward)
    body = _ask(owner, {"place": str(start.pk)}).json()
    assert body["places"] == []
    assert [row["id"] for row in body["same_ward"]] == [str(other.pk)]


@pytest.mark.parametrize(
    "payload",
    [
        {},
        {"coordinates": "  "},
        {"place": str(new_id()), "coordinates": "10, 106"},
    ],
)
def test_api_wants_exactly_one_of_place_and_coordinates(
    owner: Client, payload: dict[str, object]
) -> None:
    answer = _ask(owner, payload)
    assert answer.status_code == 422
    assert answer.json() == {
        "detail": "Gửi đúng một trong hai: địa điểm (place) hoặc tọa độ (coordinates)."
    }


@pytest.mark.parametrize(
    "extra",
    [{"radius_km": 2}, {"radius_km": 100}, {"place_type": "palace"}, {"radius": 3}],
)
def test_api_refuses_other_values(owner: Client, extra: dict[str, object]) -> None:
    assert _ask(owner, {"coordinates": "10, 106", **extra}).status_code == 422


def test_api_refuses_text_that_is_no_point(owner: Client) -> None:
    answer = _ask(owner, {"coordinates": "https://maps.app.goo.gl/AbCd"})
    assert answer.status_code == 400
    assert answer.json()["detail"].startswith("Link này không chứa tọa độ.")


def test_a_hidden_place_is_in_no_result_and_no_ward_list_without_the_pin(owner: Client) -> None:
    ward = _ward().pk
    start = _at("Phở Gió", 10.0, ward=ward)
    shown = [_at("Cà phê Mộc", 10.001), make_place("Quán Chưa Đo", ward=ward)]
    hidden = [
        _at("Nhà CANARY-PRIVATE", 10.001, nsfw=True),
        make_place("Hẻm CANARY-PRIVATE", ward=ward, nsfw=True),
    ]

    def answers() -> list[str]:
        return [
            owner.get(PAGE, {"place": str(start.pk)}).content.decode(),
            owner.post(PAGE, {"coordinates": "10, 106", "pv_mode": "PUBLIC"}).content.decode(),
            _ask(owner, {"place": str(start.pk)}).content.decode(),
            _ask(owner, {"coordinates": "10, 106"}).content.decode(),
        ]

    for answer in answers():
        assert str(shown[0].pk) in answer
        assert "CANARY-PRIVATE" not in answer
        assert not [place for place in hidden if str(place.pk) in answer]

    # The same places are there to be found: with the PIN the page from the place has both.
    unlock(owner)
    opened = owner.get(PAGE, {"place": str(start.pk)}).content.decode()
    for place in (*shown, *hidden):
        assert str(place.pk) in opened


def test_api_unknown_hidden_and_trashed_places_answer_alike(owner: Client) -> None:
    hidden = _at("Nhà CANARY-PRIVATE", 10.0, nsfw=True)
    trashed = _at("Quán xóa", 10.0)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)
    unknown = owner.get(f"/api/places/{new_id()}")
    for key in (new_id(), hidden.pk, trashed.pk):
        answer = _ask(owner, {"place": str(key)})
        assert (answer.status_code, answer.json()) == (404, unknown.json())
