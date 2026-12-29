from datetime import datetime
from pathlib import Path
from typing import Any

import pytest
from django.test import Client

from apps.collection.tests.factories import make_collection
from apps.fiction.tests.factories import make_fiction
from apps.media import errors, services
from apps.media.models import Media
from apps.media.tests.factories import T0, drop_copies, picture_bytes, private_picture, upload
from apps.sync import services as sync
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import change_token, make_owner_client, unlock

LIST = "/admin/media/media/"
ADD = f"{LIST}add/"
pytestmark = pytest.mark.django_db


@pytest.fixture
def owner(monkeypatch: pytest.MonkeyPatch) -> Client:
    class Clock:
        def now(self) -> datetime:
            return T0

    monkeypatch.setattr(vault, "clock", Clock())
    client = make_owner_client()
    unlock(client)
    return client


def test_admin_adds_poster_then_adds_batch_and_can_change_or_delete(
    owner: Client, drive: Path
) -> None:
    story = make_fiction("Truyện A")
    collection = make_collection("Bộ B")
    add_page = owner.get(ADD).content.decode()
    assert add_page.index("Bộ B (Bộ sưu tập)</option>") < add_page.index(
        "Truyện A (Truyện)</option>"
    )
    assert "multiple" in add_page
    assert "Tệp ảnh" in add_page
    poster = upload("poster.jpg", data=picture_bytes("JPEG", size=(1200, 1800)))
    response = owner.post(ADD, {"entry": story.pk, "pictures": poster}, follow=True)
    first = Media.objects.get()
    html = response.content.decode()
    for text in (
        "Đã thêm 1 ảnh.",
        "Truyện A (Truyện)",
        "1200 \N{MULTIPLICATION SIGN} 1800",
        "14/12/2026 10:05",
        f"/api/nsfw/media/{first.pk}/small",
    ):
        assert text in html
    response = owner.post(
        ADD,
        {
            "entry": collection.pk,
            "pictures": [
                upload(),
                upload(data=picture_bytes(color="blue")),
                upload(data=private_picture()),
            ],
        },
        follow=True,
    )
    assert "Đã thêm 3 ảnh." in response.content.decode()
    one, two, three = Media.objects.filter(entry=collection).order_by("id")
    assert one.is_primary
    assert not two.is_primary
    assert not three.is_primary
    two_url = f"{LIST}{two.pk}/change/"
    assert (
        owner.post(two_url, {**change_token(owner, two_url), "is_primary": "on"}).status_code == 302
    )
    one.refresh_from_db()
    two.refresh_from_db()
    assert not one.is_primary
    assert two.is_primary
    trashed = owner.post(f"{LIST}{one.pk}/delete/", {"post": "yes"}, follow=True)
    assert "Đã bỏ ảnh vào Thùng rác." in trashed.content.decode()
    one.refresh_from_db()
    assert one.deleted_at is not None
    assert not one.is_primary
    assert (drive / services.original_path(one)).is_file()


def test_admin_shows_file_errors(owner: Client) -> None:
    entry = make_fiction("Rejected synthetic upload")
    result = owner.post(
        ADD, {"entry": entry.pk, "pictures": [upload(), upload("fake.jpg", data=b"bad")]}
    )
    assert f"fake.jpg: {errors.NotAPicture.public_message}" in result.content.decode()
    assert not Media.objects.exists()
    for files, error in (
        ([], errors.NoPicture),
        ([upload() for _ in range(11)], errors.TooManyFiles),
    ):
        assert (
            error.public_message
            in owner.post(ADD, {"entry": entry.pk, "pictures": files}).content.decode()
        )


def test_admin_has_no_mark_on_a_picture_and_says_whose_it_is(owner: Client, drive: Path) -> None:
    entry = make_fiction("Synthetic poster owner")
    [row] = services.add_media(entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()])
    form = owner.get(f"{LIST}{row.pk}/change/").context["adminform"].form
    assert [name for name in form.fields if name != "pv_state"] == ["is_primary", "caption"]
    assert "Ảnh thuộc về mục này và ẩn theo mục." in owner.get(ADD).content.decode()


def test_a_picture_is_linked_where_the_page_can_load_it(owner: Client, drive: Path) -> None:
    normal = make_fiction("Synthetic normal owner")
    hidden = make_fiction("CANARY-PRIVATE picture owner", nsfw=True)
    [shown], [private] = (
        services.add_media(entry.pk, mode=PrivacyMode.PRIVATE, files=[file])
        for entry, file in ((normal, upload()), (hidden, upload(data=picture_bytes(color="blue"))))
    )
    for page in (LIST, f"{LIST}{private.pk}/change/"):  # with the PIN
        address = f"/api/nsfw/media/{private.pk}/small"
        assert f'<img src="{address}"' in owner.get(page).content.decode()
        assert owner.get(address).status_code == 200
    owner.post("/privacy/lock/")
    html = owner.get(LIST).content.decode()
    assert f'<img src="/api/media/{shown.pk}/small"' in html
    assert str(private.pk) not in html
    assert "/api/nsfw/" not in html
    assert owner.get(f"/api/media/{shown.pk}/small").status_code == 200


def test_admin_shows_missing_picture_and_setup_messages(
    owner: Client, drive: Path, settings: Any
) -> None:
    entry = make_fiction("Synthetic entry with offline picture")
    [row] = services.add_media(entry.pk, mode=PrivacyMode.PRIVATE, files=[upload()])
    small = drive / services.small_path(row)
    encrypted = small.read_bytes()
    small.unlink()
    drop_copies()
    assert errors.MediaFileMissing.public_message in owner.get(LIST).content.decode()
    small.write_bytes(encrypted)
    assert f"/api/nsfw/media/{row.pk}/small" in owner.get(LIST).content.decode()
    settings.SYNC_DIR = None
    assert f"/api/nsfw/media/{row.pk}/small" in owner.get(LIST).content.decode()  # kept: the view
    drop_copies()
    assert sync.NoSyncFolder.public_message in owner.get(LIST).content.decode()
    form = owner.post(ADD, {"entry": entry.pk, "pictures": upload(data=private_picture())})
    assert sync.NoSyncFolder.public_message in form.content.decode()


def test_admin_large_request_returns_to_form_without_parsing_files(owner: Client) -> None:
    from uuid import uuid4

    result = owner.post(ADD, {}, CONTENT_LENGTH=str(200 * 1024**2 + 1), follow=True)
    assert result.status_code == 200
    assert errors.UploadTooLarge.public_message in result.content.decode()

    entry_id = uuid4()
    kept = owner.post(f"{ADD}?entry={entry_id}", {}, CONTENT_LENGTH=str(200 * 1024**2 + 1))
    assert (kept.status_code, kept["Location"]) == (302, f"{ADD}?entry={entry_id}")

    for query in (
        f"?entry={entry_id}&next=https://example.test",
        "?entry=not-a-uuid",
        "?next=/admin/",
    ):
        reply = owner.post(f"{ADD}{query}", {}, CONTENT_LENGTH=str(200 * 1024**2 + 1))
        expected = f"{ADD}?entry={entry_id}" if str(entry_id) in query else ADD
        assert (reply.status_code, reply["Location"]) == (302, expected)


def test_admin_add_form_includes_the_limits_for_a_browser_upload_check(owner: Client) -> None:
    response = owner.get(ADD)
    page = response.content.decode()
    assert f'data-max-files="{services.MAX_UPLOAD_FILES}"' in page
    assert f'data-max-bytes="{services.MAX_UPLOAD_SIZE}"' in page
    assert errors.TooManyFiles.public_message in page


def test_admin_captions_on_add_edit_list_errors_and_escaping(owner: Client, drive: Path) -> None:
    story = make_fiction("Truyện có chú thích")
    add_html = owner.get(ADD).content.decode()
    assert "Dùng cho mọi ảnh lần này; sửa từng ảnh sau." in add_html
    assert 'maxlength="300"' not in add_html

    # Refused upload keeps the typed caption; too-long caption shows error at the box (no 500).
    bad_file = owner.post(
        ADD,
        {
            "entry": story.pk,
            "pictures": upload("bad.jpg", data=b"bad"),
            "caption": "Góc giữ lại",
        },
    )
    assert bad_file.status_code == 200
    assert 'value="Góc giữ lại"' in bad_file.content.decode()

    long_text = "a" * 301
    bad_caption = owner.post(ADD, {"entry": story.pk, "pictures": upload(), "caption": long_text})
    assert bad_caption.status_code == 200
    assert bad_caption.context["form"].errors["caption"] == [errors.CaptionTooLong.public_message]
    assert not Media.objects.exists()

    # Add with caption saves it on every picture.
    added = owner.post(
        ADD,
        {
            "entry": story.pk,
            "pictures": [upload("1.png"), upload("2.png", data=picture_bytes(color="blue"))],
            "caption": "Bàn cạnh cửa sổ",
        },
        follow=True,
    )
    assert added.status_code == 200
    one, two = Media.objects.filter(entry=story).order_by("id")
    assert (one.caption, two.caption) == ("Bàn cạnh cửa sổ", "Bàn cạnh cửa sổ")

    # Edit page: help text, no maxlength, too-long error at the box, valid save updates caption.
    edit_url = f"{LIST}{one.pk}/change/"
    edit_html = owner.get(edit_url).content.decode()
    assert "Ví dụ: Bàn cạnh cửa sổ. Tối đa 300 ký tự." in edit_html
    assert 'maxlength="300"' not in edit_html
    assert f'<img src="/api/nsfw/media/{one.pk}/small" width="80" alt="Bàn cạnh cửa sổ">' in (
        edit_html
    )

    bad_edit = owner.post(
        edit_url, {**change_token(owner, edit_url), "is_primary": "on", "caption": long_text}
    )
    assert bad_edit.status_code == 200
    edit_errors = bad_edit.context["adminform"].form.errors
    assert list(edit_errors) == ["caption"]
    assert edit_errors["caption"] == [errors.CaptionTooLong.public_message]
    one.refresh_from_db()
    assert one.caption == "Bàn cạnh cửa sổ"

    # Script tag in caption is escaped in list (text + alt) and on edit page (alt + input).
    xss = '<script>alert("x")</script>'
    saved_xss = owner.post(
        edit_url, {**change_token(owner, edit_url), "is_primary": "on", "caption": xss}
    )
    assert saved_xss.status_code == 302
    one.refresh_from_db()
    assert one.caption == xss

    # List column: empty → "—", 61 chars → 60 + "…", XSS escaped in cell and alt.
    [empty_pic] = services.add_media(
        story.pk,
        mode=PrivacyMode.PRIVATE,
        files=[upload("e.png", data=picture_bytes(color="green"))],
    )
    long_ok = "Chữ " * 20  # 80 chars → trimmed to 79
    services.update_media(two.pk, mode=PrivacyMode.PRIVATE, changes={"caption": long_ok})
    two.refresh_from_db()

    list_html = owner.get(LIST).content.decode()
    assert "Chú thích" in list_html
    assert xss not in list_html
    escaped = "&lt;script&gt;alert(&quot;x&quot;)&lt;/script&gt;"
    assert escaped in list_html
    assert f'alt="{escaped}"' in list_html
    assert f"{two.caption[:60]}…" in list_html
    assert f'<img src="/api/nsfw/media/{empty_pic.pk}/small" width="80" alt="">' in list_html
    assert ">—</td>" in list_html

    edit_xss_html = owner.get(edit_url).content.decode()
    assert xss not in edit_xss_html
    assert f'alt="{escaped}"' in edit_xss_html


def test_admin_add_redirects_back_to_entry_page_only_when_visible_and_editable(
    drive: Path,
) -> None:
    from uuid import uuid4

    from apps.location.tests.factories import make_place
    from apps.vault.tests.factories import make_entry

    owner = make_owner_client()
    place = make_place("Phở Gió")
    story = make_fiction("Truyện về trang")
    hidden = make_fiction("Truyện CANARY-PRIVATE ẩn", nsfw=True)
    trashed = make_fiction("Truyện trong thùng rác")
    vault.trash_entry(trashed.pk, mode=PrivacyMode.PRIVATE, now=T0)
    bare = make_entry()  # vault.Entry has no admin edit page

    def add_from(query: str, target_id: Any, color: str) -> Any:
        return owner.post(
            f"{ADD}{query}",
            {
                "entry": target_id,
                "pictures": upload(f"{color}.png", data=picture_bytes(color=color)),
            },
        )

    back_place = add_from(f"?entry={place.pk}", place.pk, "red")
    assert (back_place.status_code, back_place["Location"]) == (
        302,
        f"/admin/location/place/{place.pk}/change/",
    )

    back_story = add_from(f"?entry={story.pk}", story.pk, "blue")
    assert (back_story.status_code, back_story["Location"]) == (
        302,
        f"/admin/fiction/fiction/{story.pk}/change/",
    )

    # NSFW entry without the PIN, trashed, unknown, malformed, bare entry, and none → list.
    for query, color in (
        (f"?entry={hidden.pk}", "green"),
        (f"?entry={trashed.pk}", "yellow"),
        (f"?entry={uuid4()}", "purple"),
        ("?entry=x", "orange"),
        (f"?entry={bare.pk}", "cyan"),
        ("", "pink"),
    ):
        response = add_from(query, place.pk, color)
        assert (response.status_code, response["Location"]) == (302, LIST)
        followed = owner.get(response["Location"]).content.decode()
        assert "CANARY-PRIVATE" not in followed
        assert str(hidden.pk) not in followed

    # Without the PIN: POST with ?entry=<NSFW> and ?entry=<unknown> give identical answers.
    hidden_reply = add_from(f"?entry={hidden.pk}", place.pk, "brown")
    unknown_reply = add_from(f"?entry={uuid4()}", place.pk, "navy")
    assert (
        hidden_reply.status_code,
        hidden_reply["Location"],
        hidden_reply.content,
    ) == (
        unknown_reply.status_code,
        unknown_reply["Location"],
        unknown_reply.content,
    )
    assert hidden_reply["Location"] == LIST

    # Add page opened without the PIN, posted after the PIN opens, with ?entry=<NSFW>:
    # stays in PUBLIC mode and returns to the list with no id in Location.
    unlock(owner)
    stale_mode = owner.post(
        f"{ADD}?entry={hidden.pk}",
        {
            "pv_mode": PrivacyMode.PUBLIC.value,
            "entry": place.pk,
            "pictures": upload("teal.png", data=picture_bytes(color="teal")),
        },
    )
    assert (stale_mode.status_code, stale_mode["Location"]) == (302, LIST)
    assert str(hidden.pk) not in stale_mode["Location"]
