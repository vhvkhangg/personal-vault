"""Image keys travel in every backup, and the page says which keys and pictures are not kept
yet (docs/modules/media.md → S6a, S6b). `media` does the work through `sync.hooks`."""

from __future__ import annotations

import gzip
import logging
import sqlite3
from collections.abc import Callable
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media import adapters as media_adapters
from apps.media import services as media
from apps.media.errors import MediaFileMissing
from apps.media.models import Media, MediaKey
from apps.media.selectors import key_note, page_notes, picture_note
from apps.media.services import keys as image_keys
from apps.media.tests.factories import drop_copies, picture_bytes, private_picture, upload
from apps.sync import adapters, hooks, selectors, services
from apps.sync.models import Machine
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET
from apps.vault import services as vault
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
PAGE = "/admin/sync/machine/"
pytestmark = pytest.mark.django_db(transaction=True)


def _note(count: int) -> str:
    return (
        f"Chưa sao lưu được chìa khóa của {count} ảnh: Google Drive đang tải hoặc thiếu chìa "
        "khóa đồng bộ. App tự thử lại ở lần sao lưu tới."
    )


def _register(
    name: str,
    *,
    before_backup: hooks.BeforeBackup = lambda *, now: None,
    notes: hooks.Notes = lambda *, mode: [],
) -> None:
    hooks.register(name, before_backup=before_backup, after_sync=lambda: None, notes=notes)


@pytest.fixture
def base(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> Path:
    monkeypatch.setattr(media_adapters, "free_bytes", lambda path: 100 * 1024**3)
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    settings.APP_PORT = 0
    keys.set(SECRET)
    services.set_machine_name("desktop")
    monkeypatch.setattr(image_keys, "_identities", {})
    monkeypatch.setattr(image_keys, "_retry_key_after", {})
    return drive.parent


def _other_key(base: Path) -> tuple[UUID, bytes]:
    """The laptop's key file, as Drive brings it."""
    key_id = uuid4()
    identity = media_adapters.key_cipher.new_identity()
    sealed = adapters.seal(identity.encode("ascii"), SECRET)
    path = base / "PV-Media" / media.key_path(key_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(sealed)
    return key_id, sealed


def _add() -> Media:
    [row] = media.add_media(
        make_fiction("Truyện CANARY-PRIVATE", nsfw=True).pk,
        mode=PRIVATE,
        files=[upload(data=private_picture())],
        now=NOW,
    )
    return row


def _push(*, now: datetime) -> None:
    assert services.sync_now(now=now).sent == 1


@pytest.mark.parametrize("make", [services.backup_now, services.backup_if_due, _push])
def test_every_backup_holds_the_keys_found_in_the_folder(
    base: Path, tmp_path: Path, make: Callable[..., object]
) -> None:
    own = _add().key
    other, sealed = _other_key(base)

    make(now=NOW)

    [file] = (base / "PV-Backup").iterdir()
    copy = tmp_path / "copy.sqlite3"
    copy.write_bytes(gzip.decompress(adapters.unseal(file.read_bytes(), SECRET)))
    with closing(sqlite3.connect(copy)) as db:
        rows = dict(db.execute("SELECT key, sealed FROM media_mediakey").fetchall())
    own_file = base / "PV-Media" / media.key_path(own)
    assert rows == {own.hex: own_file.read_bytes(), other.hex: sealed}


def test_a_backup_puts_a_missing_key_file_back(base: Path) -> None:
    path = base / "PV-Media" / media.key_path(_add().key)
    before = path.read_bytes()
    path.unlink()
    services.backup_now(now=NOW)
    assert path.read_bytes() == before


def test_a_failing_hook_does_not_fail_the_backup_or_the_next_hook(
    base: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    ran: list[datetime] = []

    def broken(*, now: datetime) -> None:
        raise OSError(f"cannot read {base} with {SECRET}")

    monkeypatch.setattr(hooks, "_hooks", {})
    _register("broken", before_backup=broken)
    _register("next", before_backup=lambda *, now: ran.append(now))
    with caplog.at_level(logging.DEBUG):
        name = services.backup_now(now=NOW)
    assert (base / "PV-Backup" / name).is_file()
    assert ran == [NOW]
    machine = Machine.objects.get()
    assert (machine.backup_problem, machine.last_backup_name) == ("", name)
    assert "broken" in caplog.text
    assert "OSError" in caplog.text
    assert SECRET not in caplog.text
    assert str(base) not in caplog.text


def test_a_restored_backup_opens_its_pictures_with_no_key_file(
    base: Path, settings: Settings
) -> None:
    row = _add()
    name = services.backup_now(now=NOW)
    (base / "PV-Media" / media.key_path(row.key)).unlink()
    MediaKey.objects.all().delete()
    image_keys._identities.clear()
    drop_copies()
    with pytest.raises(MediaFileMissing):
        media.read_picture(row.pk, mode=PRIVATE, small=False)
    live = Path(settings.DATA_DIR) / "vault.sqlite3"
    adapters.database_copy.copy_to(live)

    assert services.restore_backup(name, now=NOW)

    with closing(sqlite3.connect(live)) as restored:
        restored.backup(connection.connection)
    assert not list((base / "PV-Media" / "keys").iterdir())
    assert media.read_picture(row.pk, mode=PRIVATE, small=False).data == private_picture()


def test_the_page_counts_the_images_whose_key_is_not_kept_until_a_backup_keeps_it(
    base: Path,
) -> None:
    entries = [make_fiction("Truyện A"), make_fiction("Truyện CANARY-PRIVATE", nsfw=True)]
    for color, entry in zip(("red", "blue", "green"), (*entries, entries[0]), strict=True):
        media.add_media(
            entry.pk,
            mode=PRIVATE,
            files=[upload(data=picture_bytes(color=color))],
            now=NOW,
        )
    client = make_owner_client()
    unlock(client)
    all_here = "Ảnh: 3 ảnh, đã giữ đủ trên máy này."
    assert key_note(mode=PRIVATE) is None
    assert selectors.machine_status(mode=PRIVATE).notes == [all_here]
    assert "Chưa sao lưu được chìa khóa" not in client.get(PAGE).content.decode()

    MediaKey.objects.all().delete()  # as before this machine kept keys
    vault.trash_entry(entries[1].pk, mode=PRIVATE, now=NOW)

    assert key_note(mode=PRIVATE) == _note(3)
    assert selectors.machine_status(mode=PRIVATE).notes == [all_here, _note(3)]
    page = client.get(PAGE).content.decode()
    assert f"<p>{_note(3)}</p>" in page
    assert page.index("Bản sao lưu gần nhất") < page.index(all_here) < page.index(_note(3))
    public = selectors.machine_status(mode=PUBLIC).notes
    assert public == hooks.page_notes(mode=PUBLIC)
    assert public[1] == _note(3).replace("3 ảnh", "một số ảnh")  # the same line, no number

    services.backup_now(now=NOW + timedelta(minutes=1))
    assert key_note(mode=PRIVATE) is None
    assert "Chưa sao lưu được chìa khóa" not in client.get(PAGE).content.decode()


@pytest.mark.parametrize("mode", list(PrivacyMode))
def test_a_hook_is_told_the_mode_its_lines_are_for(
    base: Path, monkeypatch: pytest.MonkeyPatch, mode: PrivacyMode
) -> None:
    monkeypatch.setattr(hooks, "_hooks", {})
    _register("synthetic", notes=lambda *, mode: [mode.value])
    assert selectors.machine_status(mode=mode).notes == [mode.value]


# --- the line on the pictures kept on this machine (S6b) ----------------------------------------


def _notes() -> list[str]:
    return selectors.machine_status(mode=PRIVATE).notes


def _missing_note(count: int, *, of: int) -> str:
    return (
        f"Ảnh: {of} ảnh, {count} ảnh chưa có trên máy này. App tự tải dần khi đang mở; cần "
        "Google Drive đang chạy và có mạng."
    )


def test_the_page_says_there_is_no_image(base: Path) -> None:
    assert _notes() == ["Ảnh: chưa có ảnh nào."]


def test_a_machine_not_turned_on_has_no_picture_line(base: Path) -> None:
    _add()
    Machine.objects.all().delete()
    assert _notes() == []


def test_the_page_counts_the_pictures_not_here_until_a_run_keeps_them(
    base: Path, settings: Settings
) -> None:
    rows = [_add(), _add(), _add()]
    vault.trash_entry(rows[2].entry_id, mode=PRIVATE, now=NOW)
    all_here = "Ảnh: 3 ảnh, đã giữ đủ trên máy này."
    client = make_owner_client()
    unlock(client)
    assert _notes() == [all_here]
    assert f"<p>{all_here}</p>" in client.get(PAGE).content.decode()

    here = Path(settings.DATA_DIR) / "media"
    (here / media.small_path(rows[0])).unlink()  # one file of two is not enough
    assert _notes() == [_missing_note(1, of=3)]
    (here / media.original_path(rows[2])).unlink()  # the image of a trashed entry
    assert _notes() == [_missing_note(2, of=3)]
    drop_copies()
    assert _notes() == [_missing_note(3, of=3)]
    assert f"<p>{_missing_note(3, of=3)}</p>" in client.get(PAGE).content.decode()

    media.keep_pictures()
    assert _notes() == [all_here]


def test_the_real_registration_keeps_the_pictures_after_a_sync(base: Path) -> None:
    _add()
    drop_copies()
    assert _notes() == [_missing_note(1, of=1)]
    hooks.run_after_sync()
    assert _notes() == ["Ảnh: 1 ảnh, đã giữ đủ trên máy này."]


@pytest.mark.parametrize("has_room", [False, True])
def test_the_page_says_when_the_disk_is_too_full_to_go_on(
    base: Path, monkeypatch: pytest.MonkeyPatch, has_room: bool
) -> None:
    _add()
    enough = 5 * 1024**3 + 31 * 1024**2
    monkeypatch.setattr(
        media_adapters, "free_bytes", lambda path: enough if has_room else enough - 1
    )
    assert _notes() == ["Ảnh: 1 ảnh, đã giữ đủ trên máy này."]  # nothing to fetch: no warning
    drop_copies()
    full = (
        "Ảnh: 1 ảnh, 1 ảnh chưa có trên máy này. Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải: "
        "dọn bớt ổ đĩa, app sẽ tự tải tiếp."
    )
    assert _notes() == [_missing_note(1, of=1) if has_room else full]


@pytest.mark.parametrize("has_copies", [True, False])
def test_the_picture_line_has_no_number_without_the_pin(base: Path, has_copies: bool) -> None:
    _add()
    if not has_copies:
        drop_copies()
    line = picture_note(mode=PUBLIC)
    assert page_notes(mode=PUBLIC) == hooks.page_notes(mode=PUBLIC) == [line]
    assert ("đã giữ đủ" in line, "còn ảnh chưa có" in line) == (has_copies, not has_copies)
    assert not any(character.isdigit() for character in line)


def test_the_page_opens_without_the_lines_of_a_hook_that_fails(
    base: Path, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def broken(*, mode: PrivacyMode) -> list[str]:
        raise OSError(f"cannot read {base} with {SECRET}")

    monkeypatch.setattr(hooks, "_hooks", {})
    _register("broken", notes=broken)
    _register("next", notes=lambda *, mode: ["Dòng của phần khác"])
    client = make_owner_client()
    unlock(client)
    response = client.get(PAGE)
    assert response.status_code == 200
    assert "<p>Dòng của phần khác</p>" in response.content.decode()
    assert "broken" in caplog.text
    assert "OSError" in caplog.text
    assert SECRET not in caplog.text
    assert str(base) not in caplog.text
