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
from apps.location.tests.factories import PRIVATE, T0, country_id, currency_id, make_place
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
        "price",
        "currency",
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
    for label in (
        "Tên",
        "Loại",
        "Trạng thái",
        "Ghé gần nhất",
        "Địa chỉ",
        "Điểm",
        "Giá",
        "★",
        "Cập nhật",
    ):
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


def test_the_photo_box_of_a_place_is_exactly_this(
    owner: Client, settings: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Notes share the box and add a line to it; a place has none."""
    place = make_place("Quán có hai ảnh")
    edit = f"{LIST}{place.pk}/change/"
    link = f'<p><a href="{MEDIA_ADD}?entry={place.pk}">Thêm ảnh</a></p></div>'
    assert f'<div class="readonly">Chưa có ảnh.{link}' in owner.get(edit).content.decode()

    configure_drive(settings, tmp_path, monkeypatch)
    one, two = media.add_media(
        place.pk, mode=PRIVATE, files=[upload(), upload(data=picture_bytes(color="blue"))]
    )
    media.update_media(one.pk, mode=PRIVATE, changes={"caption": "Cửa sổ"})
    figure = (
        '<figure style="display: inline-block; vertical-align: top; max-width: 10rem; '
        'margin: 0 .5rem .5rem 0;">'
    )
    assert (
        f'<div class="readonly">{figure}<img src="/api/media/{one.pk}/small" width="80" '
        f'alt="Cửa sổ"><figcaption>Cửa sổ</figcaption></figure>{figure}'
        f'<img src="/api/media/{two.pk}/small" width="80" alt=""></figure>{link}'
    ) in owner.get(edit).content.decode()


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


def test_place_price_admin_form_column_validation_and_reopen(owner: Client) -> None:
    vnd = currency_id("VND")
    usd = currency_id("USD")
    help_text = "Cho một người, một vé hoặc một đêm. Ví dụ: 45.000 hoặc 50.000 - 80.000."
    error_text = "Giá ghi như 45.000 hoặc 50.000 - 80.000, số nhỏ đứng trước."

    # Add form: Giá and Tiền tệ after Tọa độ; Tiền tệ starts at VND; help text matches spec.
    add_page = owner.get(ADD)
    add_form = add_page.context["adminform"].form
    fields = list(add_form.fields)
    assert fields[fields.index("coordinates") + 1 : fields.index("coordinates") + 3] == [
        "price",
        "currency",
    ]
    assert add_form["price"].label == "Giá"
    assert add_form["price"].help_text == help_text
    assert add_form["currency"].label == "Tiền tệ"
    assert str(add_form["currency"].value()) == vnd

    # Create Phở Gió with "50k-80k" and coordinates; verify column and edit page.
    created = owner.post(
        ADD,
        {
            "name": "Phở Gió",
            "coordinates": "10.772300, 106.698000",
            "price": "50k-80k",
            "currency": vnd,
        },
    )
    assert created.status_code == 302
    pho = Place.objects.get()
    assert (pho.price_low, pho.price_high, str(pho.currency_id)) == (50_000, 80_000, vnd)

    # Also create an unpriced place and a free place and a USD place to verify the column.
    unpriced = make_place("Chỗ chưa ghi giá")
    make_place("Công viên", price="0")
    make_place("Quán Mỹ", price="1,250.50", currency=usd)

    list_html = owner.get(LIST).content.decode()
    assert list_html.index(">Điểm<") < list_html.index(">Giá<")
    assert '<th scope="col" class="column-price_display">' in list_html
    assert "o=" not in list_html.split('class="column-price_display"', 1)[1].split("</th>", 1)[0]
    assert '<td class="field-price_display">50.000 \u2013 80.000 VND</td>' in list_html
    assert '<td class="field-price_display">Miễn phí</td>' in list_html
    assert '<td class="field-price_display">1,250.50 USD</td>' in list_html
    assert '<td class="field-price_display">—</td>' in list_html

    # On edit page with coordinates: "Mở trên Google Maps" stays right after Tọa độ, before Giá.
    edit_url = f"{LIST}{pho.pk}/change/"
    edit_page = owner.get(edit_url)
    edit_html = edit_page.content.decode()
    assert (
        edit_html.index("Tọa độ")
        < edit_html.index("Mở trên Google Maps")
        < edit_html.index('name="price"')
        < edit_html.index('name="currency"')
    )
    edit_form = edit_page.context["adminform"].form
    assert edit_form["price"].value() == "50.000 - 80.000"
    assert str(edit_form["currency"].value()) == vnd

    # On editing an unpriced place, Tiền tệ starts at VND and saving untouched writes nothing.
    unpriced_url = f"{LIST}{unpriced.pk}/change/"
    unpriced_page = owner.get(unpriced_url)
    assert str(unpriced_page.context["adminform"].form["currency"].value()) == vnd
    rev_unpriced = unpriced.rev
    outbox_unpriced = SyncChange.objects.filter(entity_id=unpriced.pk).count()
    assert (
        owner.post(
            unpriced_url,
            {**form_token(unpriced_page), "name": "Chỗ chưa ghi giá", "price": "", "currency": vnd},
        ).status_code
        == 302
    )
    unpriced.refresh_from_db()
    assert unpriced.rev == rev_unpriced
    assert unpriced.currency_id is None
    assert SyncChange.objects.filter(entity_id=unpriced.pk).count() == outbox_unpriced

    # Saving Phở Gió without changing its value writes nothing.
    rev_before = pho.rev
    outbox_before = SyncChange.objects.filter(entity_id=pho.pk).count()
    assert (
        owner.post(
            edit_url,
            {
                **form_token(edit_page),
                "name": "Phở Gió",
                "coordinates": "10.772300, 106.698000",
                "price": "50.000 - 80.000",
                "currency": vnd,
            },
        ).status_code
        == 302
    )
    pho.refresh_from_db()
    assert pho.rev == rev_before
    assert SyncChange.objects.filter(entity_id=pho.pk).count() == outbox_before

    # Wrong text keeps what was typed with the spec message at the box, and writes nothing.
    bad = owner.post(
        edit_url,
        {
            **form_token(owner.get(edit_url)),
            "name": "Phở Gió",
            "coordinates": "10.772300, 106.698000",
            "price": "80-50",
            "currency": vnd,
        },
    )
    assert bad.status_code == 200
    bad_form = bad.context["adminform"].form
    assert bad_form.errors == {"price": [error_text]}
    assert bad_form["price"].value() == "80-50"
    assert 'value="80-50"' in bad.content.decode()
    pho.refresh_from_db()
    assert (pho.price_low, pho.price_high, pho.rev) == (50_000, 80_000, rev_before)

    # Emptying the box clears all three columns.
    assert (
        owner.post(
            edit_url,
            {
                **form_token(owner.get(edit_url)),
                "name": "Phở Gió",
                "coordinates": "10.772300, 106.698000",
                "price": "",
                "currency": vnd,
            },
        ).status_code
        == 302
    )
    pho.refresh_from_db()
    assert (pho.price_low, pho.price_high, pho.currency_id) == (None, None, None)


def test_place_price_filter_ranges_edges_currency_and_unknown_value(owner: Client) -> None:
    usd = currency_id("USD")
    # Only ranges in use show up in the sidebar.
    make_place("Chỉ USD", price="10.00", currency=usd)
    make_place("USD miễn phí", price="0", currency=usd)
    make_place("Không có giá")
    only_usd_page = owner.get(LIST)
    assert "?price=" not in only_usd_page.content.decode()
    assert not any(
        getattr(spec, "parameter_name", None) == "price"
        for spec in only_usd_page.context["cl"].filter_specs
    )

    edges = [
        ("Edge 0", "0", "free"),
        ("Edge 1", "1", "under_50k"),
        ("Edge 49999", "49.999", "under_50k"),
        ("Edge 50000", "50.000", "50k_100k"),
        ("Edge 99999", "99.999 - 300.000", "50k_100k"),
        ("Edge 100000", "100.000", "100k_200k"),
        ("Edge 199999", "199.999", "100k_200k"),
        ("Edge 200000", "200.000", "200k_500k"),
        ("Edge 499999", "499.999", "200k_500k"),
        ("Edge 500000", "500.000", "500k_up"),
    ]
    for name, price_value, _bucket in edges:
        make_place(name, price=price_value)

    full_html = owner.get(LIST).content.decode()
    for label in (
        "Miễn phí",
        "Dưới 50.000",
        "50.000 \u2013 dưới 100.000",
        "100.000 \u2013 dưới 200.000",
        "200.000 \u2013 dưới 500.000",
        "Từ 500.000",
    ):
        assert label in full_html

    by_bucket: dict[str, set[str]] = {}
    for name, _price_value, bucket in edges:
        by_bucket.setdefault(bucket, set()).add(name)

    for bucket, expected_names in by_bucket.items():
        page = owner.get(LIST, {"price": bucket})
        assert page.status_code == 200
        shown = {row.names.get(is_primary=True).text for row in page.context["cl"].result_list}
        assert shown == expected_names

    # Unknown filter value shows nothing.
    unknown = owner.get(LIST, {"price": "khong-ton-tai"})
    assert unknown.status_code == 200
    assert list(unknown.context["cl"].result_list) == []


def test_place_price_admin_currency_switches_empty_dropdown_and_untouched_saves(
    owner: Client,
) -> None:
    vnd = currency_id("VND")
    usd = currency_id("USD")
    kwd = currency_id("KWD")
    error_text = "Giá ghi như 45.000 hoặc 50.000 - 80.000, số nhỏ đứng trước."

    # Saving untouched writes no outbox row for VND, USD, and KWD.
    for name, typed, cur, expected_box in (
        ("Quán VND", "50.000 - 80.000", vnd, "50.000 - 80.000"),
        ("Quán USD", "1,250.50", usd, "1,250.50"),
        ("Quán KWD", "5.000 - 12.000", kwd, "5.000 - 12.000"),
    ):
        row = make_place(name, price=typed, currency=cur)
        url = f"{LIST}{row.pk}/change/"
        page = owner.get(url)
        form = page.context["adminform"].form
        assert form["price"].value() == expected_box
        rev_before = row.rev
        outbox_before = SyncChange.objects.filter(entity_id=row.pk).count()
        assert (
            owner.post(
                url,
                {**form_token(page), "name": name, "price": expected_box, "currency": cur},
            ).status_code
            == 302
        )
        row.refresh_from_db()
        assert row.rev == rev_before
        assert SyncChange.objects.filter(entity_id=row.pk).count() == outbox_before

    # KWD -> VND through the form (single and range) rescales whole units.
    kwd_single = make_place("Form KWD đơn", price="5.000", currency=kwd)
    url = f"{LIST}{kwd_single.pk}/change/"
    page = owner.get(url)
    assert (
        owner.post(
            url, {**form_token(page), "name": "Form KWD đơn", "price": "5.000", "currency": vnd}
        ).status_code
        == 302
    )
    kwd_single.refresh_from_db()
    assert (kwd_single.price_low, kwd_single.price_high, str(kwd_single.currency_id)) == (
        5,
        None,
        vnd,
    )

    kwd_range = make_place("Form KWD khoảng", price="5.000 - 12.000", currency=kwd)
    url = f"{LIST}{kwd_range.pk}/change/"
    page = owner.get(url)
    assert (
        owner.post(
            url,
            {
                **form_token(page),
                "name": "Form KWD khoảng",
                "price": "5.000 - 12.000",
                "currency": vnd,
            },
        ).status_code
        == 302
    )
    kwd_range.refresh_from_db()
    assert (kwd_range.price_low, kwd_range.price_high, str(kwd_range.currency_id)) == (5, 12, vnd)

    # Another box fails first, then the form is submitted again with price still untouched -> 5 VND.
    kwd_retry = make_place("Form KWD lỗi trước", price="5.000", currency=kwd)
    url = f"{LIST}{kwd_retry.pk}/change/"
    first_try = owner.post(
        url,
        {
            **form_token(owner.get(url)),
            "name": "Form KWD lỗi trước",
            "price": "5.000",
            "currency": vnd,
            "rating": "99",
        },
    )
    assert first_try.status_code == 200
    assert list(first_try.context["adminform"].form.errors) == ["rating"]
    kwd_retry.refresh_from_db()
    assert (kwd_retry.price_low, str(kwd_retry.currency_id)) == (5_000, kwd)
    second_try = owner.post(
        url,
        {
            **form_token(first_try),
            "name": "Form KWD lỗi trước",
            "price": "5.000",
            "currency": vnd,
            "rating": "8",
        },
    )
    assert second_try.status_code == 302
    kwd_retry.refresh_from_db()
    assert (kwd_retry.price_low, str(kwd_retry.currency_id), kwd_retry.rating) == (5, vnd, 8)

    # VND 50.000 -> USD through the form becomes 50,000.00 USD.
    vnd_place = make_place("Form VND", price="50.000", currency=vnd)
    url = f"{LIST}{vnd_place.pk}/change/"
    page = owner.get(url)
    assert (
        owner.post(
            url, {**form_token(page), "name": "Form VND", "price": "50.000", "currency": usd}
        ).status_code
        == 302
    )
    vnd_place.refresh_from_db()
    assert (vnd_place.price_low, str(vnd_place.currency_id)) == (5_000_000, usd)
    assert owner.get(url).context["adminform"].form["price"].value() == "50,000.00"

    # USD 4.50 -> VND (and "---------") refused with nothing written; USD 4.00 -> 4 VND.
    usd_place = make_place("Form USD", price="4.50", currency=usd)
    url = f"{LIST}{usd_place.pk}/change/"
    rev_before = usd_place.rev
    for target in (vnd, ""):
        bad = owner.post(
            url,
            {**form_token(owner.get(url)), "name": "Form USD", "price": "4.50", "currency": target},
        )
        assert bad.status_code == 200
        assert bad.context["adminform"].form.errors == {"price": [error_text]}
    usd_place.refresh_from_db()
    assert (usd_place.price_low, str(usd_place.currency_id), usd_place.rev) == (
        450,
        usd,
        rev_before,
    )

    four_usd = make_place("Form USD 4", price="4.00", currency=usd)
    url = f"{LIST}{four_usd.pk}/change/"
    assert (
        owner.post(
            url,
            {**form_token(owner.get(url)), "name": "Form USD 4", "price": "4.00", "currency": ""},
        ).status_code
        == 302
    )
    four_usd.refresh_from_db()
    assert (four_usd.price_low, str(four_usd.currency_id)) == (4, vnd)

    # USD place with "---------" and a new typed price "50000" saves as 50.000 VND, not USD.
    switch_box = make_place("Form đổi trống", price="12.50", currency=usd)
    url = f"{LIST}{switch_box.pk}/change/"
    assert (
        owner.post(
            url,
            {
                **form_token(owner.get(url)),
                "name": "Form đổi trống",
                "price": "50000",
                "currency": "",
            },
        ).status_code
        == 302
    )
    switch_box.refresh_from_db()
    assert (switch_box.price_low, str(switch_box.currency_id)) == (50_000, vnd)

    # Limit case in form: 10^13 VND -> USD is refused with nothing written.
    huge_form = make_place("Form lớn", price=str(10**13))
    url = f"{LIST}{huge_form.pk}/change/"
    huge_box = owner.get(url).context["adminform"].form["price"].value()
    huge_rev = huge_form.rev
    refused = owner.post(
        url,
        {**form_token(owner.get(url)), "name": "Form lớn", "price": huge_box, "currency": usd},
    )
    assert refused.status_code == 200
    assert refused.context["adminform"].form.errors == {"price": [error_text]}
    huge_form.refresh_from_db()
    assert (huge_form.price_low, str(huge_form.currency_id), huge_form.rev) == (
        10**13,
        vnd,
        huge_rev,
    )

    # Empty price + "---------" on an unpriced place stays empty.
    blank = make_place("Form trống")
    url = f"{LIST}{blank.pk}/change/"
    assert (
        owner.post(
            url, {**form_token(owner.get(url)), "name": "Form trống", "price": "", "currency": ""}
        ).status_code
        == 302
    )
    blank.refresh_from_db()
    assert (blank.price_low, blank.price_high, blank.currency_id) == (None, None, None)


def test_place_filters_stay_active_when_empty_and_hide_when_unselected(owner: Client) -> None:
    # A bare place gives none of the five filters any choices in the sidebar.
    make_place("Chỗ trơn")
    unfiltered = owner.get(LIST)
    active_params = {
        getattr(spec, "parameter_name", None) for spec in unfiltered.context["cl"].filter_specs
    }
    assert active_params.isdisjoint({"place_type", "status", "price", "province", "country"})

    province = Province.objects.get(name="Tỉnh Lâm Đồng")
    for param, value in (
        ("place_type", "food"),
        ("status", "visited"),
        ("price", "free"),
        ("province", str(province.pk)),
        ("country", country_id("JP")),
    ):
        filtered = owner.get(LIST, {param: value})
        assert filtered.status_code == 200
        assert list(filtered.context["cl"].result_list) == []
