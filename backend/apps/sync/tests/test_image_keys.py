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
from apps.sync.tests.damage import execute, overwrite_pages, save_test_db, writes_lost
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
    before_install: hooks.BeforeInstall = lambda *, old, now: None,
    notes: hooks.Notes = lambda *, mode: [],
) -> None:
    hooks.register(
        name,
        before_backup=before_backup,
        before_install=before_install,
        after_sync=lambda: None,
        notes=notes,
    )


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


# --- keys that only the database being replaced still has (N4b) ---------------------------------

KEY_TABLE = "type = 'table' AND name = 'media_mediakey'"
KEY_INDEX = "type = 'index' AND tbl_name = 'media_mediakey'"


def _live(settings: Settings) -> Path:
    return Path(settings.DATA_DIR) / "vault.sqlite3"


def _kept_in(path: Path) -> dict[str, bytes]:
    with closing(sqlite3.connect(path)) as db:
        return dict(db.execute("SELECT key, sealed FROM media_mediakey").fetchall())


@pytest.fixture
def older(base: Path, settings: Settings) -> str:
    """A backup made before this machine had a key; the database in use then got its own and
    the laptop's, and no key file is left on Drive."""
    name = services.backup_now(now=NOW)
    _add()
    _other_key(base)
    media.keep_keys(now=NOW)
    for file in (base / "PV-Media" / "keys").iterdir():
        file.unlink()
    save_test_db(_live(settings))
    assert len(_kept_in(_live(settings))) == 2
    return name


def test_an_older_backup_opens_the_pictures_whose_key_only_the_old_database_has(
    base: Path, settings: Settings
) -> None:
    name = services.backup_now(now=NOW)
    row = _add()
    _push(now=NOW + timedelta(minutes=1))
    (base / "PV-Media" / media.key_path(row.key)).unlink()
    image_keys._identities.clear()
    drop_copies()
    live = _live(settings)
    save_test_db(live)
    before = live.read_bytes()

    assert services.restore_backup(name, now=NOW)

    [aside] = live.parent.glob("vault.sqlite3.before-restore-*")
    assert aside.read_bytes() == before
    with closing(sqlite3.connect(live)) as restored:
        restored.backup(connection.connection)
    assert not list((base / "PV-Media" / "keys").iterdir())
    assert media.read_picture(row.pk, mode=PRIVATE, small=False).data == private_picture()


def test_a_key_in_both_databases_is_kept_as_the_backup_has_it(
    base: Path, settings: Settings
) -> None:
    _add()
    name = services.backup_now(now=NOW)
    live = _live(settings)
    save_test_db(live)

    def rows() -> list[tuple[object, ...]]:
        with closing(sqlite3.connect(live)) as db:
            return db.execute("SELECT key, sealed, kept_at FROM media_mediakey").fetchall()

    in_backup = rows()
    assert len(in_backup) == 1
    execute(live, "UPDATE media_mediakey SET sealed = ?", b"another copy")

    assert services.restore_backup(name, now=NOW)

    assert rows() == in_backup


def test_a_damaged_index_does_not_hide_the_old_keys(older: str, settings: Settings) -> None:
    live = _live(settings)
    keys = _kept_in(live)
    overwrite_pages(live, KEY_INDEX)
    assert services.restore_backup(older, now=NOW)
    assert _kept_in(live) == keys


@pytest.mark.parametrize("state", ["missing", "garbage", "no table", "unreadable table"])
def test_an_old_database_without_readable_keys_adds_nothing_and_the_restore_goes_on(
    older: str, settings: Settings, state: str, caplog: pytest.LogCaptureFixture
) -> None:
    live = _live(settings)
    keys = _kept_in(live)
    if state == "missing":
        live.unlink()
    elif state == "garbage":
        live.write_bytes(b"not a database " * 500)
    elif state == "no table":
        execute(live, "DROP TABLE media_mediakey")
    else:
        overwrite_pages(live, KEY_TABLE)

    assert services.restore_backup(older, now=NOW)

    assert _kept_in(live) == {}
    if state == "unreadable table":  # the index still names them
        assert all(str(UUID(key)) in caplog.text for key in keys)


def test_an_old_key_that_cannot_be_read_is_logged_by_id_and_the_others_are_added(
    older: str, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    live = _live(settings)
    (bad, _), (good, sealed) = _kept_in(live).items()
    execute(live, "UPDATE media_mediakey SET sealed = 'CANARY-PRIVATE' WHERE key = ?", bad)

    assert services.restore_backup(older, now=NOW)

    assert _kept_in(live) == {good: sealed}
    assert str(UUID(bad)) in caplog.text
    assert "CANARY-PRIVATE" not in caplog.text


def _go_on_with(path: Path) -> None:
    """The app starts on this database, with nothing opened yet."""
    with closing(sqlite3.connect(path)) as restored:
        restored.backup(connection.connection)
    image_keys._identities.clear()


def _changed_inside(sealed: bytes) -> bytes:
    return sealed[:-4] + bytes(byte ^ 0xFF for byte in sealed[-4:])


@pytest.fixture
def opened(monkeypatch: pytest.MonkeyPatch) -> list[bytes]:
    """Every sealed key given to `open_secret`, which takes about 2 s each in real use."""
    seen: list[bytes] = []
    real = services.open_secret

    def counting(data: bytes) -> bytes:
        seen.append(data)
        return real(data)

    monkeypatch.setattr(services, "open_secret", counting)
    return seen


@pytest.mark.parametrize("state", ["changed", "empty", "too big"])
def test_a_damaged_old_key_is_not_kept_and_never_stands_in_the_way_of_the_good_file(
    older: str,
    base: Path,
    settings: Settings,
    caplog: pytest.LogCaptureFixture,
    opened: list[bytes],
    state: str,
) -> None:
    live = _live(settings)
    (bad, good_bytes), (other, other_bytes) = _kept_in(live).items()
    damaged = {
        "changed": _changed_inside(good_bytes),
        "empty": b"",
        "too big": good_bytes.ljust(image_keys.MAX_KEY_FILE_SIZE + 1, b"\0"),
    }[state]
    execute(live, "UPDATE media_mediakey SET sealed = ? WHERE key = ?", damaged, bad)
    opened.clear()

    assert services.restore_backup(older, now=NOW)

    assert (damaged in opened) == (state != "too big")  # that one is refused by its size alone
    assert _kept_in(live) == {other: other_bytes}
    assert str(UUID(bad)) in caplog.text
    _go_on_with(live)
    file = base / "PV-Media" / media.key_path(UUID(bad))
    media.keep_keys(now=NOW)
    assert not file.exists()  # the other computer can still put its good copy there
    file.write_bytes(good_bytes)
    media.keep_keys(now=NOW)
    assert bytes(MediaKey.objects.get(pk=UUID(bad)).sealed) == good_bytes


def test_an_old_key_is_not_kept_while_no_sync_key_here_opens_it(
    older: str, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    live = _live(settings)
    (locked, _), (other, other_bytes) = _kept_in(live).items()
    identity = media_adapters.key_cipher.new_identity()
    sealed = adapters.seal(identity.encode("ascii"), SECRET.replace("A", "B"))
    execute(live, "UPDATE media_mediakey SET sealed = ? WHERE key = ?", sealed, locked)

    assert services.restore_backup(older, now=NOW)

    assert _kept_in(live) == {other: other_bytes}
    assert str(UUID(locked)) in caplog.text


def test_only_the_keys_the_backup_lacks_are_opened(
    base: Path, settings: Settings, opened: list[bytes]
) -> None:
    _add()
    name = services.backup_now(now=NOW)
    _, lacking = _other_key(base)
    media.keep_keys(now=NOW)
    save_test_db(_live(settings))
    opened.clear()

    assert services.restore_backup(name, now=NOW)

    assert opened == [lacking]
    assert len(_kept_in(_live(settings))) == 2


def test_each_old_key_gets_its_own_bytes_when_the_index_points_at_another_row(
    older: str, settings: Settings
) -> None:
    live = _live(settings)
    (one, sealed_one), (two, sealed_two) = _kept_in(live).items()
    with writes_lost(live, KEY_INDEX):  # the index still has the two rows the other way round
        for before, after in ((one, "swap"), (two, one), ("swap", two)):
            execute(live, "UPDATE media_mediakey SET key = ? WHERE key = ?", after, before)

    assert services.restore_backup(older, now=NOW)

    assert _kept_in(live) == {one: sealed_two, two: sealed_one}


def test_an_old_key_that_only_the_index_names_never_gets_the_bytes_of_another(
    older: str, settings: Settings, caplog: pytest.LogCaptureFixture
) -> None:
    live = _live(settings)
    (gone, sealed), (other, other_bytes) = _kept_in(live).items()
    renamed = uuid4().hex
    with writes_lost(live, KEY_INDEX):
        execute(live, "UPDATE media_mediakey SET key = ? WHERE key = ?", renamed, gone)

    assert services.restore_backup(older, now=NOW)

    assert _kept_in(live) == {renamed: sealed, other: other_bytes}
    assert str(UUID(gone)) in caplog.text


def test_a_failing_hook_stops_neither_the_restore_nor_the_next_hook(
    base: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    ran: list[datetime] = []

    def broken(*, old: sqlite3.Connection, now: datetime) -> None:
        raise OSError(f"cannot read {base} with {SECRET}")

    name = services.backup_now(now=NOW)
    save_test_db(_live(settings))
    monkeypatch.setattr(hooks, "_hooks", {})
    _register("broken", before_install=broken)
    _register("next", before_install=lambda *, old, now: ran.append(now))

    assert services.restore_backup(name, now=NOW)

    assert ran == [NOW]
    assert "broken" in caplog.text
    assert SECRET not in caplog.text
    assert str(base) not in caplog.text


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
