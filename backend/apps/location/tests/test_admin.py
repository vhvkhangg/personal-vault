from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django import forms
from django.test import Client

from apps.fiction.tests.factories import make_fiction
from apps.location.models import Place, Province, Ward
from apps.location.tests.factories import PRIVATE, T0, country_id, make_place
from apps.media import services as media
from apps.media.tests.factories import configure_drive, drop_copies, picture_bytes, upload
from apps.vault import services as vault
from apps.vault.models import RATING_MESSAGE, SyncChange, Tag
from shared.ids import new_id
from tests.helpers import assert_pin_page, change_token, form_token, make_owner_client, unlock

LIST = "/admin/location/place/"
ADD = f"{LIST}add/"
AUTOCOMPLETE = "/admin/autocomplete/"
PROVINCES = "/admin/location/province/"
WARDS = "/admin/location/ward/"
MEDIA_ADD = "/admin/media/media/add/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner() -> Client:
    return make_owner_client()  # a place needs no PIN


def test_add_visited_place_and_show_address_rating_and_map(owner: Client) -> None:
    response = owner.get(ADD)
    form = response.context["adminform"].form
    assert list(form.fields) == [
        "name",
        "place_type",
        "status",
        "last_visited_on",
        "street",
        "ward",
        "province",
        "country",
        "coordinates",
        "rating",
        "review",
        "tags",
        "favorite",
    ]
    assert form["name"].label == "Tên"
    assert str(form["country"].value()) == country_id("VN")
    assert form.fields["review"].widget.attrs["rows"] == 10
    assert "Mở trên Google Maps" not in response.content.decode()
    ward = Ward.objects.get(name="Phường Bến Thành")
    tag = Tag.objects.get(name="HE")
    created = owner.post(
        ADD,
        {
            "name": "Phở Gió",
            "place_type": "food",
            "status": "visited",
            "ward": ward.pk,
            "street": "12 Hoa Sữa",
            "coordinates": "10.772300, 106.698000",
            "rating": 8,
            "review": "Nước dùng trong, nên gọi tái nạm.",
            "tags": [tag.pk],
        },
    )
    assert created.status_code == 302
    place = Place.objects.get()
    assert (place.province_id, place.rating) == (ward.province_id, 8)
    assert str(place.country_id) == country_id("VN")
    assert list(place.tag_links.values_list("tag_id", flat=True)) == [tag.pk]
    vault.set_favorite(place.pk, mode=PRIVATE, now=T0, favorite=True)
    html = owner.get(LIST).content.decode()
    for label in ("Tên", "Loại", "Trạng thái", "Ghé gần nhất", "Địa chỉ", "Điểm", "★", "Cập nhật"):
        assert f">{label}<" in html
    for cell in (
        "Phở Gió",
        "Quán ăn",
        "Đã đến",
        "12 Hoa Sữa, Phường Bến Thành, Thành phố Hồ Chí Minh",
        "14/12/2026 16:20",
        "8",
    ):
        assert f">{cell}<" in html
    edit = f"{LIST}{place.pk}/change/"
    response = owner.get(edit)
    assert response.context["adminform"].form["province"].value() == ward.province_id
    html = response.content.decode()
    assert (
        'href="https://www.google.com/maps/search/?api=1&amp;query=10.772300%2C106.698000"'
        ' target="_blank" rel="noopener noreferrer">Mở trên Google Maps</a>'
    ) in html
    assert "Chưa có ảnh." in html
    assert f'href="{MEDIA_ADD}?entry={place.pk}">Thêm ảnh</a>' in html
    assert (
        owner.post(
            edit, {**form_token(response), "name": "Phở Gió", "coordinates": "", "rating": ""}
        ).status_code
        == 302
    )
    place.refresh_from_db()
    assert (place.latitude, place.longitude, place.rating) == (None, None, None)
    assert "Mở trên Google Maps" not in owner.get(edit).content.decode()


def test_want_to_go_filter_then_edit_and_show_foreign_address(owner: Client) -> None:
    lam_dong = Province.objects.get(name="Tỉnh Lâm Đồng")
    assert (
        owner.post(
            ADD,
            {
                "name": "Hồ Tuyền Lâm",
                "place_type": "nature",
                "status": "want",
                "province": lam_dong.pk,
            },
        ).status_code
        == 302
    )
    place = Place.objects.get()
    html = owner.get(LIST, {"status": "want", "province": str(lam_dong.pk)}).content.decode()
    assert "Hồ Tuyền Lâm" in html
    assert "Muốn đến" in html
    assert "Hồ Tuyền Lâm" not in owner.get(LIST, {"status": "visited"}).content.decode()
    edit = f"{LIST}{place.pk}/change/"
    assert (
        owner.post(
            edit,
            {
                **change_token(owner, edit),
                "name": "Hồ Tuyền Lâm",
                "place_type": "nature",
                "status": "visited",
                "province": lam_dong.pk,
                "rating": 9,
            },
        ).status_code
        == 302
    )
    place.refresh_from_db()
    assert (place.status, place.rating) == ("visited", 9)
    assert (
        owner.post(
            ADD,
            {
                "name": "Ichiran Shibuya",
                "country": country_id("JP"),
                "street": "1-22-7 Jinnan, Shibuya, Tokyo",
            },
        ).status_code
        == 302
    )
    html = owner.get(LIST, {"country": country_id("JP")}).content.decode()
    assert "1-22-7 Jinnan, Shibuya, Tokyo" in html
    assert "Hồ Tuyền Lâm" not in html


def test_validation_messages_are_attached_to_the_correct_fields(owner: Client) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    province = Province.objects.get(name="Tỉnh Lâm Đồng")
    cases: list[tuple[dict[str, str | UUID], str, str]] = [
        (
            {"ward": ward.pk, "province": province.pk}, "ward",
            "Phường/xã này thuộc Thành phố Hồ Chí Minh, không thuộc tỉnh/thành đã chọn. "
            "Để trống ô Tỉnh/thành thì app tự điền.",
        ),
        (
            {"ward": ward.pk, "country": country_id("JP")}, "ward",
            "Phường/xã và tỉnh/thành chỉ dùng cho địa điểm ở Việt Nam. Ở nước khác, "
            "ghi cả địa chỉ vào ô Số nhà, đường.",
        ),
        ({"coordinates": "10,7723 106,698"}, "coordinates",
         "Tọa độ là vĩ độ, kinh độ dạng số thập phân, ví dụ: 10.772300, 106.698000."),
        ({"coordinates": "200, 106.7"}, "coordinates",
         "Tọa độ là vĩ độ, kinh độ dạng số thập phân, ví dụ: 10.772300, 106.698000."),
        ({"street": "a" * 201}, "street", "Số nhà, đường dài quá 200 ký tự."),
        ({"review": "a" * 20_001}, "review", "Nhận xét dài quá 20 000 ký tự."),
        ({"rating": "8.5"}, "rating", RATING_MESSAGE),
    ]  # fmt: skip
    for data, field, message in cases:
        response = owner.post(ADD, {"name": "Phở Gió", **data})
        assert response.context["adminform"].form.errors[field] == [message]
    assert not Place.objects.exists()


def test_autocomplete_hides_closed_wards_but_keeps_the_current_ward(owner: Client) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    place = make_place(ward=ward.pk)
    query = {
        "app_label": "location",
        "model_name": "place",
        "field_name": "ward",
        "term": "BẾN THÀNH",
    }
    assert {"id": str(ward.pk), "text": str(ward)} in owner.get(AUTOCOMPLETE, query).json()[
        "results"
    ]
    Ward.objects.filter(pk=ward.pk).update(closed=True)
    assert str(ward.pk) not in {
        row["id"] for row in owner.get(AUTOCOMPLETE, query).json()["results"]
    }
    edit = f"{LIST}{place.pk}/change/"
    page = owner.get(edit)
    assert "Phường Bến Thành" in page.content.decode()
    assert "(đã sáp nhập)" in page.content.decode()
    assert (
        owner.post(
            edit,
            {
                **form_token(page),
                "name": "Phở Gió",
                "ward": ward.pk,
                "province": ward.province_id,
                "review": "Hay",
            },
        ).status_code
        == 302
    )
    place.refresh_from_db()
    assert (place.ward_id, place.review) == (ward.pk, "Hay")
    assert Client().get(AUTOCOMPLETE, query).status_code == 302  # to the login


@pytest.mark.parametrize("origin_closed", [False, True], ids=["open-origin", "closed-origin"])
def test_editing_ward_in_admin_moves_the_place_when_the_province_box_is_unchanged(
    owner: Client,
    origin_closed: bool,
) -> None:
    ward = Ward.objects.get(name="Phường Bến Thành")
    destination = Ward.objects.get(name="Phường Xuân Hương - Đà Lạt")
    place = make_place(ward=ward.pk)
    if origin_closed:
        Ward.objects.filter(pk=ward.pk).update(closed=True)
        Province.objects.filter(pk=ward.province_id).update(closed=True)
    edit = f"{LIST}{place.pk}/change/"
    page = owner.get(edit)
    form = page.context["adminform"].form
    assert form["province"].value() == ward.province_id

    edited = owner.post(
        edit,
        {
            **form_token(page),
            "name": "Phở Gió",
            "ward": destination.pk,
            "province": form["province"].value(),
        },
    )

    assert edited.status_code == 302
    place.refresh_from_db()
    assert (place.ward_id, place.province_id) == (destination.pk, destination.province_id)


def test_unit_pages_are_read_only_sorted_searchable_and_filterable(owner: Client) -> None:
    ward = Ward.objects.select_related("province").get(name="Phường Bến Thành")
    province = Province.objects.get(name="Tỉnh An Giang")
    for url, row in ((PROVINCES, province), (WARDS, ward)):
        page = owner.get(url)
        assert page.context["has_add_permission"] is False
        rows = list(page.context["cl"].result_list)
        assert [unit.position for unit in rows] == sorted(unit.position for unit in rows)
        view = owner.get(f"{url}{row.pk}/change/")
        assert view.status_code == 200
        assert not view.context["has_change_permission"]
        assert not view.context["has_delete_permission"]
        assert owner.get(f"{url}add/").status_code == 403
        assert owner.post(f"{url}{row.pk}/change/", {"name": "Sửa thử"}).status_code == 403
        assert owner.get(f"{url}{row.pk}/delete/").status_code == 403
    assert province == owner.get(PROVINCES).context["cl"].result_list[0]
    assert list(owner.get(PROVINCES, {"q": "an giang"}).context["cl"].result_list) == [province]
    page = owner.get(WARDS, {"q": "bến thành", "province": str(ward.province_id)})
    assert list(page.context["cl"].result_list) == [ward]


def test_place_photos_show_main_first_and_media_add_preset(
    owner: Client,
    settings: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    place = make_place()
    edit = f"{LIST}{place.pk}/change/"
    assert "Chưa có ảnh." in owner.get(edit).content.decode()
    media_dir = configure_drive(settings, tmp_path, monkeypatch)
    primary, secondary = media.add_media(
        place.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="blue"), name="second.png")],
    )
    html = owner.get(edit).content.decode()
    assert f'<img src="/api/media/{primary.pk}/small" width="80" alt="">' in html
    assert html.index(f"/api/media/{primary.pk}/small") < html.index(
        f"/api/media/{secondary.pk}/small"
    )
    unlock(owner)
    address = f"/api/nsfw/media/{primary.pk}/small"
    assert f'<img src="{address}" width="80" alt="">' in owner.get(edit).content.decode()
    assert owner.get(address).status_code == 200
    for blob in media_dir.rglob("*"):
        if blob.is_file():
            blob.unlink()
    drop_copies()
    problem = media.picture_problem(primary)
    assert problem is not None
    assert problem in owner.get(edit).content.decode()
    preset = owner.get(MEDIA_ADD, {"entry": str(place.pk)})
    assert preset.context["form"]["entry"].value() == place.pk
    assert "Phở Gió (Địa điểm)" in preset.content.decode()
    for value in ("not-a-uuid", str(new_id())):
        html = owner.get(MEDIA_ADD, {"entry": value}).content.decode()
        assert f'<option value="{place.pk}" selected>' not in html


def test_a_place_page_is_not_sent_once_the_pin_ended(
    owner: Client,
    settings: Any,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    pin_ends: Callable[[Client], None],
) -> None:
    """Its photos may take a while to open, and with the PIN it offers every tag, also one that
    only an NSFW entry has."""
    place = make_place()
    configure_drive(settings, tmp_path, monkeypatch)
    [photo] = media.add_media(place.pk, mode=PRIVATE, files=[upload()])
    group = vault.create_group(mode=PRIVATE, name="Synthetic group")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name="CANARY-PRIVATE")
    vault.tag_entry(make_fiction("CANARY-PRIVATE", nsfw=True).pk, tag.pk, mode=PRIVATE, now=T0)
    edit = f"{LIST}{place.pk}/change/"
    assert "CANARY-PRIVATE" not in owner.get(edit).content.decode()
    unlock(owner)
    page = owner.get(edit).content.decode()
    assert "CANARY-PRIVATE" in page
    assert f"/api/nsfw/media/{photo.pk}/small" in page

    pin_ends(owner)
    assert_pin_page(owner.get(edit), back_to=edit)


def test_trashed_picture_does_not_show_on_place_page_until_restored(
    owner: Client, settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = make_place("Quán có ảnh vào thùng rác")
    configure_drive(settings, tmp_path, monkeypatch)
    [photo] = media.add_media(place.pk, mode=PRIVATE, files=[upload()])
    edit = f"{LIST}{place.pk}/change/"
    assert f"/api/media/{photo.pk}/small" in owner.get(edit).content.decode()

    media.trash_media(photo.pk, mode=PRIVATE, now=T0)
    after_trash = owner.get(edit).content.decode()
    assert f"/api/media/{photo.pk}/small" not in after_trash
    assert "Chưa có ảnh." in after_trash

    media.restore_media(photo.pk, mode=PRIVATE)
    assert f"/api/media/{photo.pk}/small" in owner.get(edit).content.decode()


def test_place_photos_show_caption_under_picture_as_alt_and_escape_html(
    owner: Client, settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    place = make_place("Quán có chú thích ảnh")
    configure_drive(settings, tmp_path, monkeypatch)
    [plain] = media.add_media(
        place.pk,
        mode=PRIVATE,
        files=[upload("plain.png", data=picture_bytes(color="red"))],
        caption="Bàn cạnh cửa sổ",
    )
    [empty] = media.add_media(
        place.pk,
        mode=PRIVATE,
        files=[upload("empty.png", data=picture_bytes(color="blue"))],
        caption="",
    )
    xss = '<script>alert("x")</script>'
    [scripted] = media.add_media(
        place.pk,
        mode=PRIVATE,
        files=[upload("xss.png", data=picture_bytes(color="green"))],
        caption=xss,
    )

    edit = f"{LIST}{place.pk}/change/"
    html = owner.get(edit).content.decode()
    figure_open = (
        '<figure style="display: inline-block; vertical-align: top; max-width: 10rem; '
        'margin: 0 .5rem .5rem 0;">'
    )
    assert (
        f'{figure_open}<img src="/api/media/{plain.pk}/small" width="80" alt="Bàn cạnh cửa sổ">'
        "<figcaption>Bàn cạnh cửa sổ</figcaption></figure>" in html
    )
    assert f'{figure_open}<img src="/api/media/{empty.pk}/small" width="80" alt=""></figure>' in (
        html
    )
    escaped = "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;"
    assert xss not in html
    assert (
        f'<img src="/api/media/{scripted.pk}/small" width="80" alt="{escaped}">'
        f"<figcaption>{escaped}</figcaption>" in html
    )
    assert f'href="{MEDIA_ADD}?entry={place.pk}">Thêm ảnh</a>' in html


def test_place_address_truncates_and_deletion_moves_to_trash(owner: Client) -> None:
    place = make_place(street="A" * 70)
    assert f">{'A' * 60}…</td>" in owner.get(LIST).content.decode()
    assert owner.post(f"{LIST}{place.pk}/delete/", {"post": "yes"}).status_code == 302
    place.refresh_from_db()
    assert place.deleted_at is not None


def test_last_visited_on_walkthrough_9_validation_and_unchanged_save(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FixedClock:
        def now(self) -> datetime:
            return datetime(2026, 12, 20, 9, 20, tzinfo=UTC)

    monkeypatch.setattr(vault, "clock", FixedClock())
    help_text = (
        "Ví dụ: 20/12/2026, 12/2026 hoặc 2026. Lần sau ghé lại thì sửa ngày ở đây. "
        "Điền ngày thì trạng thái tự thành Đã đến."
    )
    error_text = (
        "Ngày ghi như 12/05/2019, 05/2019 hoặc 2019, từ năm 1900 đến hôm nay; "
        "để trống nếu không nhớ."
    )

    add_page = owner.get(ADD)
    add_form = add_page.context["adminform"].form
    field_names = list(add_form.fields)
    assert field_names.index("last_visited_on") == field_names.index("status") + 1
    assert add_form["last_visited_on"].label == "Ghé gần nhất"
    assert add_form["last_visited_on"].help_text == help_text
    widget = add_form.fields["last_visited_on"].widget
    assert isinstance(widget, forms.TextInput)
    assert widget.attrs.get("autocomplete") == "off"
    assert 'name="last_visited_on"' in add_page.content.decode()
    assert 'autocomplete="off"' in str(add_form["last_visited_on"])

    pho = make_place("Phở Gió", status="visited")
    lake = make_place("Hồ Tuyền Lâm", status="want")
    pho_edit = f"{LIST}{pho.pk}/change/"
    lake_edit = f"{LIST}{lake.pk}/change/"

    # Walk-through 9: Phở Gió gets 20/12/2026; list shows the date and "—" when empty.
    page = owner.get(pho_edit)
    edit_fields = list(page.context["adminform"].form.fields)
    assert edit_fields.index("last_visited_on") == edit_fields.index("status") + 1
    assert (
        owner.post(
            pho_edit,
            {
                **form_token(page),
                "name": "Phở Gió",
                "status": "visited",
                "last_visited_on": "20/12/2026",
            },
        ).status_code
        == 302
    )
    pho.refresh_from_db()
    assert pho.last_visited_on == "2026-12-20"
    list_html = owner.get(LIST).content.decode()
    assert '<td class="field-last_visited">20/12/2026</td>' in list_html
    assert '<td class="field-last_visited">—</td>' in list_html

    # Opening Phở Gió shows 20/12/2026; typing over it keeps only the latest date.
    reopened = owner.get(pho_edit)
    assert reopened.context["adminform"].form["last_visited_on"].value() == "20/12/2026"
    assert (
        owner.post(
            pho_edit,
            {
                **form_token(reopened),
                "name": "Phở Gió",
                "status": "visited",
                "last_visited_on": "12/2026",
            },
        ).status_code
        == 302
    )
    pho.refresh_from_db()
    assert pho.last_visited_on == "2026-12"

    # Opening and saving without touching the box writes nothing (12/2026 == 2026-12).
    untouched = owner.get(pho_edit)
    assert untouched.context["adminform"].form["last_visited_on"].value() == "12/2026"
    rev_before = pho.rev
    outbox_before = SyncChange.objects.filter(entity_id=pho.pk).count()
    assert (
        owner.post(
            pho_edit,
            {
                **form_token(untouched),
                "name": "Phở Gió",
                "status": "visited",
                "last_visited_on": "12/2026",
            },
        ).status_code
        == 302
    )
    pho.refresh_from_db()
    assert pho.rev == rev_before
    assert SyncChange.objects.filter(entity_id=pho.pk).count() == outbox_before

    # Refused date keeps what was typed, marks this field, and writes nothing.
    before_bad = owner.get(pho_edit)
    bad = owner.post(
        pho_edit,
        {
            **form_token(before_bad),
            "name": "Phở Gió",
            "status": "visited",
            "last_visited_on": "31/02/2026",
        },
    )
    assert bad.status_code == 200
    bad_form = bad.context["adminform"].form
    assert bad_form.errors == {"last_visited_on": [error_text]}
    assert bad_form["last_visited_on"].value() == "31/02/2026"
    assert 'value="31/02/2026"' in bad.content.decode()
    pho.refresh_from_db()
    assert (pho.last_visited_on, pho.rev) == ("2026-12", rev_before)

    # A valid typed date gets no bogus error when another field fails validation.
    other_bad = owner.post(
        pho_edit,
        {
            **form_token(owner.get(pho_edit)),
            "name": "Phở Gió",
            "status": "visited",
            "last_visited_on": "20/12/2026",
            "street": "a" * 201,
        },
    )
    assert other_bad.status_code == 200
    assert list(other_bad.context["adminform"].form.errors) == ["street"]

    # Walk-through 9: on Hồ Tuyền Lâm (Muốn đến), typing 2026 also sets Đã đến.
    lake_page = owner.get(lake_edit)
    assert (
        owner.post(
            lake_edit,
            {
                **form_token(lake_page),
                "name": "Hồ Tuyền Lâm",
                "status": "want",
                "last_visited_on": "2026",
            },
        ).status_code
        == 302
    )
    lake.refresh_from_db()
    assert (lake.last_visited_on, lake.status) == ("2026", "visited")
