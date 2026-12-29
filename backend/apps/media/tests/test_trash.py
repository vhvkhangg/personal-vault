"""Pictures in the trash (docs/modules/media.md → In the trash)."""

from __future__ import annotations

import re
from datetime import datetime, timedelta
from hashlib import sha256
from itertools import product
from pathlib import Path
from typing import Any, cast
from uuid import UUID, uuid4

import pytest
from django.db import IntegrityError, transaction

from apps.fiction.tests.factories import make_fiction
from apps.location.tests.factories import make_place
from apps.media import adapters, errors, selectors, services
from apps.media.models import ContentType, Media
from apps.media.tests.factories import (
    T0,
    drop_copies,
    picture_bytes,
    private_picture,
    upload,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import (
    PAGE_MODE_FIELD,
    STALE_BULK_DELETE_MESSAGE,
    STALE_CHECK_FIELD,
    STALE_DELETE_MESSAGE,
)
from apps.vault.models import Entry, SyncChange
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC
MEDIA_ADMIN = "/admin/media/media/"
TRASH_URL = "/admin/trash/"
RESTORE_URL = "/admin/trash/restore/"
CONFIRM_DELETE_URL = "/admin/trash/delete/confirm/"
DELETE_URL = "/admin/trash/delete/"
CONFIRM_EMPTY_URL = "/admin/trash/empty/confirm/"
EMPTY_URL = "/admin/trash/empty/"
API_URL = "/api/media"
NSFW_API_URL = "/api/nsfw/media"

pytestmark = pytest.mark.django_db


class _FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def now(self) -> datetime:
        return self.current


def _files(root: Path) -> dict[str, bytes]:
    if not root.exists():
        return {}
    return {
        path.relative_to(root).as_posix(): path.read_bytes()
        for path in root.rglob("*")
        if path.is_file()
    }


def _row_form(html: str, *, action: str, item_id: UUID) -> dict[str, str]:
    pattern = re.compile(
        rf'<form method="post" action="{re.escape(action)}"[^>]*>(.*?)</form>',
        re.DOTALL,
    )
    for match in pattern.finditer(html):
        body = match.group(1)
        if f'name="id" value="{item_id}"' not in body:
            continue
        return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', body))
    raise AssertionError(f"form {action} for {item_id} not found")


def _single_form(html: str, *, action: str) -> dict[str, str]:
    match = re.search(
        rf'<form method="post" action="{re.escape(action)}"[^>]*>(.*?)</form>',
        html,
        re.DOTALL,
    )
    assert match is not None, f"form {action} not found"
    return dict(re.findall(r'<input type="hidden" name="([^"]+)" value="([^"]*)"', match.group(1)))


def _table_row_ids(html: str) -> list[str]:
    return re.findall(
        r'<form method="post" action="/admin/trash/restore/"[^>]*>.*?'
        r'<input type="hidden" name="id" value="([^"]+)"',
        html,
        re.DOTALL,
    )


# --- Walk-throughs 1 and 2 (admin Media + Thùng rác) ----------------------------------


def test_walkthrough_1_and_2_admin_trash_restore_purge_and_empty(
    drive: Path, settings: Any, monkeypatch: pytest.MonkeyPatch
) -> None:
    t1 = T0 + timedelta(minutes=10)
    clock = _FakeClock(t1)
    monkeypatch.setattr(vault, "clock", clock)
    here = Path(settings.DATA_DIR) / "media"

    place = make_place("Phở Gió")
    [pic] = services.add_media(place.pk, mode=PRIVATE, files=[upload()], now=T0)
    files_drive_before = _files(drive)
    files_here_before = _files(here)
    assert files_drive_before
    assert files_here_before

    owner = make_owner_client()

    # Walk-through 1: single delete page asks the spec's question and moves to trash.
    confirm_page = owner.get(f"{MEDIA_ADMIN}{pic.pk}/delete/").content.decode()
    assert confirm_page.count("Bỏ ảnh này vào Thùng rác?") == 1
    assert "không vào Thùng rác" not in confirm_page
    assert STALE_DELETE_MESSAGE not in confirm_page
    assert f'name="{STALE_CHECK_FIELD}"' not in confirm_page

    deleted = owner.post(f"{MEDIA_ADMIN}{pic.pk}/delete/", {"post": "yes"}, follow=True)
    deleted_html = deleted.content.decode()
    assert "Đã bỏ ảnh vào Thùng rác." in deleted_html
    assert str(pic.pk) not in deleted_html

    # Gone from Ảnh, from its place's page, and from live reads; files stay.
    assert selectors.list_media(place.pk, mode=PUBLIC) == []
    assert owner.get(f"{API_URL}?entry={place.pk}").json() == []
    assert owner.get(f"{API_URL}/{pic.pk}/file").status_code == 404
    assert owner.get(f"{API_URL}/{pic.pk}/small").status_code == 200
    place_html = owner.get(f"/admin/location/place/{place.pk}/change/").content.decode()
    assert f"/api/media/{pic.pk}/small" not in place_html
    assert _files(drive) == files_drive_before
    assert _files(here) == files_here_before

    # Walk-through 2: Thùng rác lists it with small picture, name, Loại "Ảnh", Xóa lúc.
    trash_html = owner.get(TRASH_URL).content.decode()
    assert f'<img src="/api/media/{pic.pk}/small"' in trash_html
    assert "Ảnh của Phở Gió (Địa điểm)" in trash_html
    assert "<td>Ảnh</td>" in trash_html
    assert "14/12/2026 10:15" in trash_html
    assert 'value="media.media"' in trash_html

    # Restore from Thùng rác brings it back as main picture.
    restored = owner.post(
        RESTORE_URL, _row_form(trash_html, action=RESTORE_URL, item_id=pic.pk), follow=True
    )
    assert "Đã khôi phục “Ảnh của Phở Gió (Địa điểm)”." in restored.content.decode()
    pic.refresh_from_db()
    assert pic.deleted_at is None
    assert pic.is_primary is True
    assert f"/api/media/{pic.pk}/small" in owner.get(MEDIA_ADMIN).content.decode()
    assert (
        f"/api/media/{pic.pk}/small"
        in owner.get(f"/admin/location/place/{place.pk}/change/").content.decode()
    )
    assert _files(drive) == files_drive_before
    assert _files(here) == files_here_before

    # Bulk delete in list asks the plural question and moves to trash.
    [second] = services.add_media(
        place.pk, mode=PRIVATE, files=[upload(data=picture_bytes(color="blue"))], now=T0
    )
    bulk_confirm = owner.post(
        MEDIA_ADMIN,
        {"action": "delete_selected", "_selected_action": [str(pic.pk), str(second.pk)]},
    ).content.decode()
    assert bulk_confirm.count("Bỏ những ảnh này vào Thùng rác?") == 1
    assert "không vào Thùng rác" not in bulk_confirm
    assert STALE_BULK_DELETE_MESSAGE not in bulk_confirm
    assert f'name="{STALE_CHECK_FIELD}"' not in bulk_confirm

    bulk_done = owner.post(
        MEDIA_ADMIN,
        {
            "action": "delete_selected",
            "post": "yes",
            "_selected_action": [str(pic.pk), str(second.pk)],
        },
        follow=True,
    )
    assert "Đã bỏ ảnh vào Thùng rác." in bulk_done.content.decode()
    assert selectors.list_media(place.pk, mode=PRIVATE) == []

    # Purge one from Thùng rác: row gone, files stay.
    trash_html = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(
        CONFIRM_DELETE_URL, _row_form(trash_html, action=CONFIRM_DELETE_URL, item_id=pic.pk)
    ).content.decode()
    assert "Xóa hẳn ảnh này? Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    purged = owner.post(
        DELETE_URL, _single_form(q_html, action=DELETE_URL), follow=True
    ).content.decode()
    assert "Đã xóa hẳn." in purged
    assert not Media.objects.filter(pk=pic.pk).exists()
    assert (
        _files(drive)[services.original_path(pic)]
        == files_drive_before[services.original_path(pic)]
    )
    assert _files(here)[services.small_path(pic)] == files_here_before[services.small_path(pic)]


# --- Main image, duplicate in trash, invalid state transitions ------------------------


def test_trashing_main_leaves_no_main_and_restore_promotes_only_when_none(drive: Path) -> None:
    story = make_fiction("Truyện hai ảnh")
    [first, second] = services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="blue"))],
        now=T0,
    )
    assert first.is_primary
    assert not second.is_primary

    trashed = services.trash_media(first.pk, mode=PRIVATE, now=T0)
    assert trashed.deleted_at == T0
    assert trashed.is_primary is False
    second.refresh_from_db()
    assert second.is_primary is False
    assert selectors.main_image(story.pk, mode=PRIVATE) is None

    # Restoring when the entry has no main picture makes it main again.
    restored = services.restore_media(first.pk, mode=PRIVATE)
    assert restored.deleted_at is None
    assert restored.is_primary is True

    # Trashing again, making `second` main, then restoring `first` keeps `second` as main.
    services.trash_media(first.pk, mode=PRIVATE, now=T0)
    services.set_primary(second.pk, mode=PRIVATE, primary=True)
    restored_again = services.restore_media(first.pk, mode=PRIVATE)
    assert restored_again.deleted_at is None
    assert restored_again.is_primary is False
    assert selectors.main_image(story.pk, mode=PRIVATE) == second


def test_database_check_refuses_trashed_primary_picture(drive: Path) -> None:
    story = make_fiction("Truyện ràng buộc")
    [pic] = services.add_media(story.pk, mode=PRIVATE, files=[upload()], now=T0)
    with pytest.raises(IntegrityError), transaction.atomic():
        Media.objects.filter(pk=pic.pk).update(deleted_at=T0)


def test_adding_same_picture_while_in_trash_raises_picture_in_trash_without_writing_files(
    drive: Path, settings: Any
) -> None:
    here = Path(settings.DATA_DIR) / "media"
    story = make_fiction("Truyện trùng thùng rác")
    other = make_fiction("Truyện khác")
    data = picture_bytes(color="green")
    [pic] = services.add_media(story.pk, mode=PRIVATE, files=[upload(data=data)], now=T0)
    services.trash_media(pic.pk, mode=PRIVATE, now=T0)

    drive_before = _files(drive)
    here_before = _files(here)
    changes_before = SyncChange.objects.count()

    with pytest.raises(errors.PictureInTrash) as caught:
        services.add_media(story.pk, mode=PRIVATE, files=[upload("again.png", data=data)], now=T0)
    assert caught.value.file_name == "again.png"
    assert (
        caught.value.public_message
        == "Ảnh này đang ở trong Thùng rác. Khôi phục nó thay vì thêm lại."
    )
    assert _files(drive) == drive_before
    assert _files(here) == here_before
    assert SyncChange.objects.count() == changes_before

    # Over HTTP: 400 with detail and file name.
    owner = make_owner_client()
    reply = owner.post(API_URL, {"entry": story.pk, "files": upload("again.png", data=data)})
    assert (reply.status_code, reply.json()) == (
        400,
        {
            "detail": "Ảnh này đang ở trong Thùng rác. Khôi phục nó thay vì thêm lại.",
            "file": "again.png",
        },
    )
    assert _files(drive) == drive_before

    # On another entry: allowed.
    assert len(services.add_media(other.pk, mode=PRIVATE, files=[upload(data=data)], now=T0)) == 1


def test_picture_in_trash_at_insert_rolls_back_the_batch(
    drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    story = make_fiction("Truyện trùng lúc ghi")
    data = picture_bytes(color="blue")
    existing = Media(
        entry=story,
        content_type=ContentType.PNG,
        size=len(data),
        width=24,
        height=18,
        sha256=sha256(data).hexdigest(),
        created_at=T0,
        deleted_at=T0,
    )

    class ConcurrentTrashFolder(adapters.MediaFolder):
        def write_new(self, rel: str, sealed: bytes) -> None:
            super().write_new(rel, sealed)
            if rel.endswith(".small.age") and existing._state.adding:
                vault.insert_record(existing)

    monkeypatch.setattr(adapters, "media_folder", lambda: ConcurrentTrashFolder(drive))
    initial = SyncChange.objects.count()
    with pytest.raises(errors.PictureInTrash) as caught:
        services.add_media(
            story.pk, mode=PUBLIC, files=[upload(), upload("late.png", data=data)], now=T0
        )
    assert caught.value.file_name == "late.png"
    assert Media.objects.get(entry=story).pk == existing.pk
    assert SyncChange.objects.count() == initial + 1


def test_invalid_transitions_answer_404_like_missing(drive: Path) -> None:
    story = make_fiction("Truyện 404")
    [pic] = services.add_media(story.pk, mode=PRIVATE, files=[upload()], now=T0)
    owner = make_owner_client()
    missing = uuid4()

    # Live picture: cannot restore or purge.
    for method, path in (
        ("post", f"{API_URL}/trash/{{}}/restore"),
        ("delete", f"{API_URL}/trash/{{}}"),
    ):
        send = getattr(owner, method)
        live_ans = send(path.format(pic.pk))
        miss_ans = send(path.format(missing))
        assert (live_ans.status_code, live_ans.content) == (404, miss_ans.content)
    with pytest.raises(errors.MediaNotFound):
        services.restore_media(pic.pk, mode=PRIVATE)
    with pytest.raises(errors.MediaNotFound):
        services.purge_media(pic.pk, mode=PRIVATE)

    # Trash once → 204; trash twice → 404.
    assert owner.delete(f"{API_URL}/{pic.pk}").status_code == 204
    again = owner.delete(f"{API_URL}/{pic.pk}")
    miss_del = owner.delete(f"{API_URL}/{missing}")
    assert (again.status_code, again.content) == (404, miss_del.content)
    with pytest.raises(errors.MediaNotFound):
        services.trash_media(pic.pk, mode=PRIVATE, now=T0)


# --- Entry goes first + files unchanged across trash, restore, purge ------------------


def test_entry_trashed_restored_purged_with_live_and_previously_trashed_pictures(
    drive: Path, settings: Any
) -> None:
    here = Path(settings.DATA_DIR) / "media"
    story = make_fiction("Truyện kèm hai ảnh")
    [live_pic, trashed_pic] = services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="blue"))],
        now=T0,
    )
    assert live_pic.is_primary is True
    services.trash_media(trashed_pic.pk, mode=PRIVATE, now=T0)
    drive_before = _files(drive)
    here_before = _files(here)

    # Trash the entry: neither picture appears in live reads nor in the picture trash.
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=1))
    assert list(selectors.media_rows(mode=PRIVATE)) == []
    assert list(selectors.trashed_media_rows(mode=PRIVATE)) == []
    for pic in (live_pic, trashed_pic):
        for small in (False, True):
            with pytest.raises(errors.MediaNotFound):
                services.read_picture(pic.pk, mode=PRIVATE, small=small)
        with pytest.raises(errors.MediaNotFound):
            services.restore_media(pic.pk, mode=PRIVATE)
        with pytest.raises(errors.MediaNotFound):
            services.purge_media(pic.pk, mode=PRIVATE)

    # Restore the entry: live picture returns still main; previously trashed stays in trash.
    vault.restore_entry(story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=2))
    assert [row.pk for row in selectors.list_media(story.pk, mode=PRIVATE)] == [live_pic.pk]
    assert selectors.get_media(live_pic.pk, mode=PRIVATE).is_primary is True
    assert [row.pk for row in selectors.trashed_media_rows(mode=PRIVATE)] == [trashed_pic.pk]
    assert _files(drive) == drive_before
    assert _files(here) == here_before

    # Copies of trashed pictures are still kept by keep_pictures.
    drop_copies()
    services.keep_pictures()
    assert _files(here) == here_before

    # Purge the entry: removes both picture rows; files stay untouched.
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=3))
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert not Media.objects.filter(entry_id=story.pk).exists()
    assert _files(drive) == drive_before
    assert _files(here) == here_before


# --- Exhaustive visibility matrix (entry live/trashed, NSFW, pic live/trashed, mode) --


@pytest.mark.parametrize(
    ("entry_trashed", "nsfw", "pic_trashed"),
    list(product([False, True], repeat=3)),
)
def test_visibility_matrix_over_every_state_and_operation(
    drive: Path, entry_trashed: bool, nsfw: bool, pic_trashed: bool
) -> None:
    name = "Truyện CANARY-PRIVATE" if nsfw else "Truyện thường"
    entry = make_fiction(name, nsfw=nsfw)
    data = private_picture() if nsfw else picture_bytes()
    [pic] = services.add_media(entry.pk, mode=PRIVATE, files=[upload(data=data)], now=T0)
    if pic_trashed:
        services.trash_media(pic.pk, mode=PRIVATE, now=T0)
    if entry_trashed:
        vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)

    for mode in (PUBLIC, PRIVATE, cast("PrivacyMode", "unknown")):
        entry_visible = not entry_trashed and (mode is PRIVATE or not nsfw)
        live_visible = entry_visible and not pic_trashed
        trashed_visible = entry_visible and pic_trashed
        small_visible = entry_visible  # both live and trashed pictures of a visible live entry

        # 1. list
        if entry_visible:
            expected_list = [pic.pk] if live_visible else []
            assert [row.pk for row in selectors.list_media(entry.pk, mode=mode)] == expected_list
        else:
            with pytest.raises(vault_reads.EntryNotFound):
                selectors.list_media(entry.pk, mode=mode)

        # 2. detail
        if live_visible:
            assert selectors.get_media(pic.pk, mode=mode).pk == pic.pk
        else:
            with pytest.raises(errors.MediaNotFound):
                selectors.get_media(pic.pk, mode=mode)

        # 3. small
        if small_visible:
            assert services.read_picture(pic.pk, mode=mode, small=True).content_type == "image/webp"
        else:
            with pytest.raises(errors.MediaNotFound):
                services.read_picture(pic.pk, mode=mode, small=True)

        # 4. original
        if live_visible:
            assert services.read_picture(pic.pk, mode=mode, small=False).data == data
        else:
            with pytest.raises(errors.MediaNotFound):
                services.read_picture(pic.pk, mode=mode, small=False)

        # 5. trash list
        expected_trash = [pic.pk] if trashed_visible else []
        assert [row.pk for row in selectors.trashed_media_rows(mode=mode)] == expected_trash

        # 6. restore (inside rollback savepoint so later iterations see the same state)
        with transaction.atomic():
            if trashed_visible:
                restored = services.restore_media(pic.pk, mode=mode)
                assert restored.deleted_at is None
            else:
                with pytest.raises(errors.MediaNotFound):
                    services.restore_media(pic.pk, mode=mode)
            transaction.set_rollback(True)

        # 7. purge (inside rollback savepoint)
        with transaction.atomic():
            if trashed_visible:
                services.purge_media(pic.pk, mode=mode)
                assert not Media.objects.filter(pk=pic.pk).exists()
            else:
                with pytest.raises(errors.MediaNotFound):
                    services.purge_media(pic.pk, mode=mode)
            transaction.set_rollback(True)


# --- Trash page merged order, privacy, watching story pictures, API empty scope -------


def test_trash_page_merges_pictures_and_entries_hides_nsfw_and_empties_visible_only(
    drive: Path,
) -> None:
    normal_story = make_fiction("Truyện thường")
    other_story = make_fiction("Truyện bỏ thùng rác")
    hidden_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    hidden_trashed_story = make_fiction("Truyện ẩn CANARY-PRIVATE", nsfw=True)

    [normal_pic] = services.add_media(normal_story.pk, mode=PRIVATE, files=[upload()], now=T0)
    [hidden_pic] = services.add_media(
        hidden_story.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0
    )

    vault.trash_entry(other_story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=1))
    services.trash_media(normal_pic.pk, mode=PRIVATE, now=T0 + timedelta(minutes=2))
    vault.trash_entry(hidden_trashed_story.pk, mode=PRIVATE, now=T0 + timedelta(minutes=3))
    services.trash_media(hidden_pic.pk, mode=PRIVATE, now=T0 + timedelta(minutes=4))

    owner = make_owner_client()

    # PUBLIC: merged newest first (normal_pic, other_story), no NSFW hint, normal image URL.
    pub_html = owner.get(TRASH_URL).content.decode()
    assert _table_row_ids(pub_html) == [str(normal_pic.pk), str(other_story.pk)]
    assert f'<img src="/api/media/{normal_pic.pk}/small"' in pub_html
    assert "/api/nsfw/" not in pub_html
    assert "CANARY-PRIVATE" not in pub_html
    assert str(hidden_pic.pk) not in pub_html

    # PUBLIC "Dọn thùng rác": asks for 2 items only, deletes normal ones, keeps NSFW ones.
    q_html = owner.post(CONFIRM_EMPTY_URL, {PAGE_MODE_FIELD: "PUBLIC"}).content.decode()
    assert (
        "Xóa hẳn cả 2 mục đang hiện trong Thùng rác (mọi trang)? "
        "Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." in q_html
    )
    done = owner.post(
        EMPTY_URL, _single_form(q_html, action=EMPTY_URL), follow=True
    ).content.decode()
    assert "Đã dọn thùng rác." in done
    assert "Thùng rác trống." in done
    assert not Entry.objects.filter(pk=other_story.pk).exists()
    assert not Media.objects.filter(pk=normal_pic.pk).exists()
    assert Entry.objects.filter(pk=hidden_trashed_story.pk, deleted_at__isnull=False).exists()
    assert Media.objects.filter(pk=hidden_pic.pk, deleted_at__isnull=False).exists()

    # With PIN: hidden picture and hidden entry are listed with /api/nsfw/media/<id>/small.
    unlock(owner)
    priv_html = owner.get(TRASH_URL).content.decode()
    assert _table_row_ids(priv_html) == [str(hidden_pic.pk), str(hidden_trashed_story.pk)]
    assert f'<img src="/api/nsfw/media/{hidden_pic.pk}/small"' in priv_html


def test_story_delete_and_empty_questions_watch_the_storys_pictures(drive: Path) -> None:
    story = make_fiction("Truyện có ảnh chờ xóa")
    [pic, trashed_pic] = services.add_media(
        story.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="blue"))],
        now=T0,
    )
    services.trash_media(trashed_pic.pk, mode=PRIVATE, now=T0)
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)

    owner = make_owner_client()
    trash_html = owner.get(TRASH_URL).content.decode()
    q_html = owner.post(
        CONFIRM_DELETE_URL, _row_form(trash_html, action=CONFIRM_DELETE_URL, item_id=story.pk)
    ).content.decode()
    delete_form = _single_form(q_html, action=DELETE_URL)

    empty_q = owner.post(CONFIRM_EMPTY_URL, {PAGE_MODE_FIELD: "PUBLIC"}).content.decode()
    empty_form = _single_form(empty_q, action=EMPTY_URL)

    # Simulate sync changing a picture (live or trashed) of the trashed story while open.
    Media.objects.filter(pk=trashed_pic.pk).update(rev=uuid4())

    stale_one = owner.post(DELETE_URL, delete_form, follow=True).content.decode()
    assert "Mục này vừa thay đổi. Xem lại Thùng rác rồi bấm lại." in stale_one
    assert Entry.objects.filter(pk=story.pk).exists()
    assert Media.objects.filter(pk__in=[pic.pk, trashed_pic.pk]).count() == 2

    stale_empty = owner.post(EMPTY_URL, empty_form, follow=True).content.decode()
    assert "Thùng rác vừa thay đổi. Xem lại rồi bấm lại." in stale_empty
    assert Entry.objects.filter(pk=story.pk).exists()
    assert Media.objects.filter(pk__in=[pic.pk, trashed_pic.pk]).count() == 2


def test_api_media_trash_endpoints_and_scoped_empty(drive: Path) -> None:
    normal_live = make_fiction("Truyện sống thường")
    normal_trashed = make_fiction("Truyện rác thường")
    nsfw_live = make_fiction("Truyện sống CANARY-PRIVATE", nsfw=True)
    nsfw_trashed = make_fiction("Truyện rác CANARY-PRIVATE", nsfw=True)

    [normal_pic_old, normal_pic_new] = services.add_media(
        normal_live.pk,
        mode=PRIVATE,
        files=[upload(), upload(data=picture_bytes(color="blue"))],
        now=T0,
    )
    [nsfw_pic] = services.add_media(
        nsfw_live.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0
    )

    vault.trash_entry(normal_trashed.pk, mode=PRIVATE, now=T0)
    vault.trash_entry(nsfw_trashed.pk, mode=PRIVATE, now=T0)
    services.trash_media(normal_pic_old.pk, mode=PRIVATE, now=T0 + timedelta(minutes=1))
    services.trash_media(normal_pic_new.pk, mode=PRIVATE, now=T0 + timedelta(minutes=2))
    services.trash_media(nsfw_pic.pk, mode=PRIVATE, now=T0 + timedelta(minutes=3))

    owner = make_owner_client()
    unlock(owner)

    # Normal list has normal trashed pictures newest first; NSFW list has only NSFW ones.
    pub_list = owner.get(f"{API_URL}/trash").json()
    assert [row["id"] for row in pub_list["items"]] == [
        str(normal_pic_new.pk),
        str(normal_pic_old.pk),
    ]
    assert pub_list["count"] == 2
    nsfw_list = owner.get(f"{NSFW_API_URL}/trash").json()
    assert [row["id"] for row in nsfw_list["items"]] == [str(nsfw_pic.pk)]
    assert nsfw_list["count"] == 1

    # Restore via API works and returns MediaOut.
    restored = owner.post(f"{API_URL}/trash/{normal_pic_old.pk}/restore")
    assert restored.status_code == 200
    assert restored.json()["id"] == str(normal_pic_old.pk)
    assert restored.json()["is_primary"] is True
    # Trash it back to test scoped empty.
    assert owner.delete(f"{API_URL}/{normal_pic_old.pk}").status_code == 204

    # /api/nsfw/trash/empty deletes ONLY NSFW entries and pictures of NSFW entries.
    emptied_nsfw = owner.post("/api/nsfw/trash/empty")
    assert (emptied_nsfw.status_code, emptied_nsfw.content) == (204, b"")
    assert not Entry.objects.filter(pk=nsfw_trashed.pk).exists()
    assert not Media.objects.filter(pk=nsfw_pic.pk).exists()
    assert Entry.objects.filter(pk=normal_trashed.pk, deleted_at__isnull=False).exists()
    assert Media.objects.filter(pk__in=[normal_pic_old.pk, normal_pic_new.pk]).count() == 2

    # Recreate NSFW trash, then /api/trash/empty deletes ONLY normal entries and pictures.
    nsfw_trashed_2 = make_fiction("Truyện rác 2 CANARY-PRIVATE", nsfw=True)
    [nsfw_pic_2] = services.add_media(
        nsfw_live.pk, mode=PRIVATE, files=[upload(data=private_picture(color="blue"))], now=T0
    )
    vault.trash_entry(nsfw_trashed_2.pk, mode=PRIVATE, now=T0)
    services.trash_media(nsfw_pic_2.pk, mode=PRIVATE, now=T0)

    emptied_pub = owner.post("/api/trash/empty")
    assert (emptied_pub.status_code, emptied_pub.content) == (204, b"")
    assert not Entry.objects.filter(pk=normal_trashed.pk).exists()
    assert not Media.objects.filter(pk__in=[normal_pic_old.pk, normal_pic_new.pk]).exists()
    assert Entry.objects.filter(pk=nsfw_trashed_2.pk, deleted_at__isnull=False).exists()
    assert Media.objects.filter(pk=nsfw_pic_2.pk, deleted_at__isnull=False).exists()

    # DELETE /api/nsfw/media/trash/{id} deletes one NSFW picture for good.
    assert owner.delete(f"{NSFW_API_URL}/trash/{nsfw_pic_2.pk}").status_code == 204
    assert not Media.objects.filter(pk=nsfw_pic_2.pk).exists()


def test_private_document_navigation_for_trashed_picture_redirects_small_and_404s_original(
    drive: Path,
) -> None:
    owner = make_owner_client()
    unlock(owner)
    entry = make_fiction("Truyện CANARY-PRIVATE ảnh rác", nsfw=True)
    [pic] = services.add_media(
        entry.pk, mode=PRIVATE, files=[upload(data=private_picture())], now=T0
    )
    services.trash_media(pic.pk, mode=PRIVATE, now=T0)
    headers = {"Sec-Fetch-Dest": "document"}

    # Original of a trashed picture is 404; small redirects to Thùng rác before reading bytes.
    (drive / services.small_path(pic)).unlink()
    drop_copies()
    assert owner.get(f"{NSFW_API_URL}/{pic.pk}/file", headers=headers).status_code == 404
    redirected = owner.get(f"{NSFW_API_URL}/{pic.pk}/small", headers=headers)
    assert redirected.status_code == 302
    assert redirected["Location"] == TRASH_URL
