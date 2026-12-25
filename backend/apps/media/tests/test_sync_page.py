"""The picture line on the sync page, and what `media` does after a sync, through `sync.hooks`
(docs/modules/media.md → Pictures kept on each machine)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters, services
from apps.media.models import Media
from apps.media.selectors import page_notes, picture_note
from apps.media.tests.factories import T0, TEST_KEY, drop_copies, private_picture, upload
from apps.sync import hooks, selectors
from apps.sync.models import Machine
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
PAGE = "/admin/sync/machine/"
pytestmark = [pytest.mark.django_db, pytest.mark.usefixtures("drive")]


def _add() -> Media:
    [row] = services.add_media(
        make_fiction("Truyện CANARY-PRIVATE", nsfw=True).pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
        now=T0,
    )
    return row


def _notes() -> list[str]:
    return selectors.machine_status(mode=PRIVATE).notes


def _missing_note(count: int, *, of: int) -> str:
    return (
        f"Ảnh: {of} ảnh, {count} ảnh chưa có trên máy này. App tự tải dần khi đang mở; cần "
        "Google Drive đang chạy và có mạng."
    )


def test_the_page_says_there_is_no_image() -> None:
    assert _notes() == ["Ảnh: chưa có ảnh nào."]


def test_a_machine_not_turned_on_has_no_picture_line() -> None:
    _add()
    Machine.objects.all().delete()
    assert _notes() == []


def test_the_page_counts_the_pictures_not_here_until_a_run_keeps_them(settings: Any) -> None:
    rows = [_add(), _add(), _add()]
    vault.trash_entry(rows[2].entry_id, mode=PRIVATE, now=T0)
    all_here = "Ảnh: 3 ảnh, đã giữ đủ trên máy này."
    client = make_owner_client()
    unlock(client)
    assert _notes() == [all_here]
    assert f"<p>{all_here}</p>" in client.get(PAGE).content.decode()

    here = Path(settings.DATA_DIR) / "media"
    (here / services.small_path(rows[0])).unlink()  # one file of two is not enough
    assert _notes() == [_missing_note(1, of=3)]
    (here / services.original_path(rows[2])).unlink()  # the image of a trashed entry
    assert _notes() == [_missing_note(2, of=3)]
    drop_copies()
    assert _notes() == [_missing_note(3, of=3)]
    page = client.get(PAGE).content.decode()
    assert page.index("Bản sao lưu gần nhất") < page.index(f"<p>{_missing_note(3, of=3)}</p>")

    services.keep_pictures()
    assert _notes() == [all_here]


def test_the_real_registration_keeps_the_pictures_after_a_sync() -> None:
    _add()
    drop_copies()
    assert _notes() == [_missing_note(1, of=1)]
    hooks.run_after_sync()
    assert _notes() == ["Ảnh: 1 ảnh, đã giữ đủ trên máy này."]


@pytest.mark.parametrize("has_room", [False, True])
def test_the_page_says_when_the_disk_is_too_full_to_go_on(
    monkeypatch: pytest.MonkeyPatch, has_room: bool
) -> None:
    _add()
    enough = 5 * 1024**3 + 31 * 1024**2
    monkeypatch.setattr(adapters, "free_bytes", lambda path: enough if has_room else enough - 1)
    assert _notes() == ["Ảnh: 1 ảnh, đã giữ đủ trên máy này."]  # nothing to fetch: no warning
    drop_copies()
    full = (
        "Ảnh: 1 ảnh, 1 ảnh chưa có trên máy này. Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải: "
        "dọn bớt ổ đĩa, app sẽ tự tải tiếp."
    )
    assert _notes() == [_missing_note(1, of=1) if has_room else full]


@pytest.mark.parametrize("has_copies", [True, False])
def test_the_picture_line_has_no_number_without_the_pin(has_copies: bool) -> None:
    _add()
    if not has_copies:
        drop_copies()
    line = picture_note(mode=PUBLIC)
    assert page_notes(mode=PUBLIC) == hooks.page_notes(mode=PUBLIC) == [line]
    assert ("đã giữ đủ" in line, "còn ảnh chưa có" in line) == (has_copies, not has_copies)
    assert not any(character.isdigit() for character in line)


@pytest.mark.parametrize("mode", list(PrivacyMode))
def test_a_hook_is_told_the_mode_its_lines_are_for(
    monkeypatch: pytest.MonkeyPatch, mode: PrivacyMode
) -> None:
    monkeypatch.setattr(hooks, "_hooks", {})
    hooks.register("synthetic", after_sync=lambda: None, notes=lambda *, mode: [mode.value])
    assert selectors.machine_status(mode=mode).notes == [mode.value]


def test_the_page_opens_without_the_lines_of_a_hook_that_fails(
    drive: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*, mode: PrivacyMode) -> list[str]:
        raise OSError(f"cannot read {drive} with {TEST_KEY}")

    monkeypatch.setattr(hooks, "_hooks", {})
    hooks.register("broken", after_sync=lambda: None, notes=broken)
    hooks.register("next", after_sync=lambda: None, notes=lambda *, mode: ["Dòng của phần khác"])
    client = make_owner_client()
    unlock(client)
    response = client.get(PAGE)
    assert response.status_code == 200
    assert "<p>Dòng của phần khác</p>" in response.content.decode()
    assert "broken" in caplog.text
    assert "OSError" in caplog.text
    assert TEST_KEY not in caplog.text
    assert str(drive) not in caplog.text
