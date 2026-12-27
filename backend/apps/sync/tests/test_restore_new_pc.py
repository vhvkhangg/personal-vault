"""Restoring without the old database: a new computer or a damaged file
(docs/modules/sync.md → Restore without the old database)."""

from __future__ import annotations

import gzip
import json
import os
import sqlite3
from collections.abc import Callable
from contextlib import closing
from dataclasses import dataclass
from datetime import timedelta
from io import StringIO
from pathlib import Path
from shutil import copytree, rmtree
from uuid import UUID, uuid4

import pytest
from django.contrib.sessions.backends.db import SessionStore
from django.core.management import call_command
from django.core.management.base import CommandError
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media.services import add_media, read_picture
from apps.media.tests.factories import private_picture, upload
from apps.sync import adapters, bundle, services
from apps.sync.models import Conflict, Machine, OutgoingBundle
from apps.sync.services.lock import using_folder
from apps.sync.tests.damage import (
    OUTGOING_INDEXES,
    OUTGOING_TABLE,
    execute,
    held_by_another_program,
    held_without_sharing,
    overwrite_pages,
    save_test_db,
)
from apps.sync.tests.fakes import FakeDriveFinder, FakeKeys, make_unreadable
from apps.sync.tests.laptop import NOW, SECRET, TwoMachines
from apps.vault.models import Entry
from shared.privacy import PrivacyMode
from shared.sync_folder import SYNC_FOLDER_FILENAME, read_sync_folder, write_sync_folder

pytestmark = pytest.mark.django_db(transaction=True)

LATER = NOW + timedelta(hours=1)
LOCKED = (
    "Chương trình khác đang giữ file dữ liệu của app. Tắt nó (hoặc khởi động lại máy) rồi thử lại."
)
NO_FOLDER = (
    "Chưa thấy thư mục Google Drive có bản sao lưu. Mở Google Drive, đợi nó tải xong rồi thử "
    "lại, hoặc chỉ rõ bằng --folder."
)
NO_KEYS_KNOWN = (
    "Chưa thấy chìa khóa để mở bản sao lưu. Đợi Google Drive tải xong, hoặc chép các file "
    "PV-Chia-khoa từ máy kia vào thư mục đồng bộ."
)
NO_KEYS = f"{NO_KEYS_KNOWN} Đừng bấm “Bật đồng bộ”: máy sẽ thành một máy mới."
NO_IDENTITY = (
    "Chưa thấy file desktop.machine.age trong thư mục PV-Sync. Đợi Google Drive tải xong rồi thử "
    "lại; nếu file đã bị xóa, lấy lại từ thùng rác của Google Drive."
)
NOT_LISTED = (
    "Không thấy bản sao lưu này trong thư mục đồng bộ. Xem tên các bản sao lưu bằng --list."
)
UNREADABLE = (
    "Không đọc được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi thử lại, hoặc chỉ rõ "
    "thư mục sao lưu bằng --folder."
)
HAS_FOLDER = "Máy này đã có thư mục đồng bộ. Đổi nó ở trang Đồng bộ."
TAKES_OVER = (
    "Máy này sẽ trở thành “desktop”. Chỉ làm vậy khi máy “desktop” cũ đã hỏng hoặc không dùng "
    "nữa: hai máy cùng tên sẽ làm hỏng đồng bộ."
)
SETS_ASIDE = "Dữ liệu đang có trên máy này được cất sang file before-restore, không bị xóa."
WAIT_FOR_DRIVE = (
    "Chỉ khôi phục khi Google Drive đã tải xong thư mục PV-Sync. Gói nào đến muộn hơn sẽ bị bỏ qua."
)
WAITING_LOST = (
    "Không đọc được một gói đang chờ gửi trong dữ liệu cũ; phần đó chỉ còn trong file "
    "before-restore."
)


@dataclass
class Fleet:
    """Two machines that synced: the desktop has a backup, then sent one more story; the
    laptop received all and sent one the desktop never saw."""

    machines: TwoMachines
    google: Path
    data: Path  # the data dir of the computer in use
    backup: str
    laptop_backup: str
    machine_id: UUID
    stories: set[UUID]

    @property
    def live(self) -> Path:
        return self.data / "vault.sqlite3"


@pytest.fixture
def fleet(keys: FakeKeys, google: Path, settings: Settings) -> Fleet:
    data = Path(settings.DATA_DIR)
    (data / "app.lock").touch()  # as wherever the app ran once
    google.mkdir()
    write_sync_folder(data, google)
    keys.set(SECRET)
    machines = TwoMachines(data)
    first = make_fiction("Truyện một CANARY-PRIVATE")
    SessionStore().create()
    assert services.sync_now(now=NOW).sent == 1
    backup = services.backup_now(now=NOW + timedelta(minutes=1))
    later = make_fiction("Truyện hai CANARY-PRIVATE")
    assert services.sync_now(now=NOW + timedelta(minutes=2)).sent == 2
    machine_id = Machine.objects.get().machine_id
    machines.on("laptop")
    assert services.sync_now(now=NOW + timedelta(minutes=3)).applied == 2
    peer = make_fiction("Truyện ba CANARY-PRIVATE")
    assert services.sync_now(now=NOW + timedelta(minutes=4)).sent == 1
    laptop_backup = Machine.objects.get().last_backup_name
    machines.on("desktop")
    return Fleet(
        machines, google, data, backup, laptop_backup, machine_id, {first.pk, later.pk, peer.pk}
    )


@pytest.fixture
def new_pc(fleet: Fleet, keys: FakeKeys, settings: Settings, tmp_path: Path) -> Fleet:
    """The desktop's disk died: an empty data dir and an empty key store, the same Drive."""
    fleet.data = tmp_path / "new"
    fleet.data.mkdir()
    settings.DATA_DIR = fleet.data
    keys.stored = None
    return fleet


def _files(*roots: Path) -> dict[Path, bytes]:
    return {path: path.read_bytes() for root in roots for path in root.rglob("*") if path.is_file()}


def _run(*arguments: str) -> str:
    output = StringIO()
    call_command("restore_backup", *arguments, stdout=output)
    return output.getvalue()


def _refused(*arguments: str) -> str:
    with pytest.raises(CommandError) as refusal:
        _run(*arguments)
    return str(refusal.value)


def _names(pc: Fleet) -> set[str]:
    return {path.name for path in pc.data.iterdir()}


def _row(path: Path, sql: str) -> tuple[object, ...]:
    with closing(sqlite3.connect(path)) as db:
        row: tuple[object, ...] = db.execute(sql).fetchone()
        return row


def _revs() -> dict[UUID, UUID]:
    return dict(Entry.objects.values_list("pk", "rev"))


# --- a new computer --------------------------------------------------------------------------


def test_a_new_computer_becomes_the_old_machine_and_syncs_on(new_pc: Fleet) -> None:
    before = _files(new_pc.google)
    bundles = _files(new_pc.google / "PV-Sync")

    assert services.restore_backup(new_pc.backup, now=LATER)

    assert _names(new_pc) == {"app.lock", "vault.sqlite3", SYNC_FOLDER_FILENAME}
    assert read_sync_folder(new_pc.data) == new_pc.google
    assert _files(new_pc.google) == before
    assert _row(new_pc.live, "SELECT count(*) FROM django_session") == (0,)
    machines = new_pc.machines
    machines.files["desktop"] = new_pc.live
    machines._load(new_pc.live)
    machine = Machine.objects.get()
    assert (machine.name, machine.machine_id) == ("desktop", new_pc.machine_id)
    assert set(_revs()) == new_pc.stories

    # Both machines go on: nothing is lost, nothing conflicts and no number is used twice.
    make_fiction("Truyện bốn CANARY-PRIVATE")
    sent = services.sync_now(now=LATER + timedelta(minutes=1)).sent
    assert sent is not None
    assert sent > 2
    desktop = _revs()
    machines.on("laptop")
    services.sync_now(now=LATER + timedelta(minutes=2))
    assert _revs() == desktop
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    machines.on("desktop")
    services.sync_now(now=LATER + timedelta(minutes=3))
    assert _revs() == desktop
    assert not Conflict.objects.filter(closed_at__isnull=True).exists()
    after = _files(new_pc.google / "PV-Sync")
    assert after.items() >= bundles.items()
    assert len(after) > len(bundles)


def test_a_restored_backup_opens_its_pictures_with_only_the_key_file(
    keys: FakeKeys, google: Path, settings: Settings, tmp_path: Path
) -> None:
    google.mkdir()
    write_sync_folder(Path(settings.DATA_DIR), google)
    keys.set(SECRET)
    services.set_machine_name("desktop")
    story = make_fiction("Truyện CANARY-PRIVATE")
    picture = upload(data=private_picture())
    [row] = add_media(story.pk, mode=PrivacyMode.PRIVATE, files=[picture], now=NOW)
    services.sync_now(now=NOW)
    name = services.backup_now(now=NOW + timedelta(minutes=1))
    settings.DATA_DIR = tmp_path / "new"
    settings.DATA_DIR.mkdir()
    keys.stored = None

    assert services.restore_backup(name, now=LATER)

    TwoMachines._load(settings.DATA_DIR / "vault.sqlite3")
    assert read_picture(row.pk, mode=PrivacyMode.PRIVATE, small=True).data
    original = read_picture(row.pk, mode=PrivacyMode.PRIVATE, small=False)
    assert original.data == private_picture()


def test_a_new_computer_lists_the_backups_of_every_machine_newest_first(new_pc: Fleet) -> None:
    listed = services.list_backups()
    assert {backup.machine for backup in listed} == {"desktop", "laptop"}
    assert listed == sorted(listed, key=lambda backup: backup.local_time, reverse=True)
    assert listed[0].name == new_pc.laptop_backup
    lines = _run("--list").splitlines()
    assert [line.split()[0] for line in lines] == [backup.name for backup in listed]
    assert list(new_pc.data.iterdir()) == []  # listing keeps nothing


def test_a_machine_that_is_known_lists_only_its_own_backups(fleet: Fleet) -> None:
    assert {backup.machine for backup in services.list_backups()} == {"desktop"}
    assert fleet.laptop_backup not in _run("--list")


def test_the_other_machines_backup_can_be_chosen_too(new_pc: Fleet) -> None:
    assert services.restore_backup(new_pc.laptop_backup, now=LATER)
    assert _row(new_pc.live, "SELECT name FROM sync_machine") == ("laptop",)


@pytest.mark.parametrize("wal", [None, b"", b"left over"])
def test_a_damaged_database_is_set_aside_byte_for_byte(fleet: Fleet, wal: bytes | None) -> None:
    damaged = b"not a database " * 500
    fleet.live.write_bytes(damaged)
    if wal is not None:
        fleet.live.with_name("vault.sqlite3-wal").write_bytes(wal)

    assert services.restore_backup(fleet.backup, now=LATER)

    [kept] = fleet.data.glob("vault.sqlite3.before-restore-????????-??????")
    assert kept.read_bytes() == damaged
    if wal is not None:
        assert kept.with_name(kept.name + "-wal").read_bytes() == wal
    assert not fleet.live.with_name("vault.sqlite3-wal").exists()
    assert _row(fleet.live, "SELECT name FROM sync_machine") == ("desktop",)


def test_a_lost_own_bundle_still_refuses_and_can_still_be_given_up(new_pc: Fleet) -> None:
    (new_pc.google / "PV-Sync" / "desktop-000001.age").unlink()
    (new_pc.google / "PV-Sync" / "desktop-000002.age").write_bytes(b"damaged")
    assert "000002" in _refused(new_pc.backup, "--yes")
    assert not new_pc.live.exists()
    assert "Bỏ hẳn gói 000002" in _run(new_pc.backup, "--yes", "--give-up")
    assert new_pc.live.exists()


# --- refusals --------------------------------------------------------------------------------


@pytest.mark.parametrize("arguments", [("--list",), ("backup", "--yes")])
def test_a_held_database_stops_everything(fleet: Fleet, arguments: tuple[str, ...]) -> None:
    named = [fleet.backup if part == "backup" else part for part in arguments]
    before = _files(fleet.data, fleet.google)
    with held_without_sharing(fleet.live):
        assert _refused(*named) == LOCKED
    assert _files(fleet.data, fleet.google) == before


def _drop_keys(pc: Fleet) -> None:
    for path in pc.google.glob("PV-Chia-khoa*.txt"):
        path.unlink()


def _drop_identity(pc: Fleet) -> None:
    (pc.google / "PV-Sync" / "desktop.machine.age").unlink()


def _change_identity(pc: Fleet) -> None:
    sealed = bundle.make_machine_file(machine="desktop", machine_id=uuid4(), secret=SECRET)
    (pc.google / "PV-Sync" / "desktop.machine.age").write_bytes(sealed)


def _swap_backup(pc: Fleet) -> None:
    folder = pc.google / "PV-Backup"
    (folder / pc.backup).write_bytes((folder / pc.laptop_backup).read_bytes())


def _damage_backup(pc: Fleet) -> None:
    sealed = adapters.seal(gzip.compress(b"not SQLite"), SECRET)
    (pc.google / "PV-Backup" / pc.backup).write_bytes(sealed)


@pytest.mark.parametrize(
    ("spoil", "message"),
    [
        (_drop_keys, NO_KEYS),
        (_drop_identity, NO_IDENTITY),
        (
            _change_identity,
            "Cơ sở dữ liệu trong bản sao lưu không thuộc máy “desktop”.",
        ),
        (_swap_backup, "Cơ sở dữ liệu trong bản sao lưu không thuộc máy “desktop”."),
        (_damage_backup, "Bản sao cơ sở dữ liệu không toàn vẹn."),
    ],
)
@pytest.mark.parametrize("has_damaged_file", [False, True])
def test_a_refusal_changes_nothing_but_the_kept_folder(
    new_pc: Fleet, spoil: Callable[[Fleet], None], message: str, has_damaged_file: bool
) -> None:
    (new_pc.data / "app.lock").touch()
    if has_damaged_file:
        new_pc.live.write_bytes(b"not a database " * 500)
    spoil(new_pc)
    before = _files(new_pc.data, new_pc.google)

    assert _refused(new_pc.backup, "--yes") == message

    after = _files(new_pc.data, new_pc.google)
    assert after.pop(new_pc.data / SYNC_FOLDER_FILENAME) == f"{new_pc.google}\n".encode()
    assert after == before


def test_an_unknown_name_keeps_no_folder(new_pc: Fleet) -> None:
    for name in ("desktop-20200101-000000.bak.age", "..\\PV-Sync\\desktop.machine.age"):
        assert _refused(name, "--yes") == NOT_LISTED
    assert _names(new_pc) == {"app.lock"}


def test_the_app_running_is_said_before_anything_is_kept(new_pc: Fleet) -> None:
    with held_by_another_program(new_pc.data):
        assert "đang chạy" in _refused(new_pc.backup, "--yes")
    assert _names(new_pc) == {"app.lock"}


def test_a_folder_in_use_is_not_changed(new_pc: Fleet) -> None:
    with using_folder():
        assert _refused(new_pc.backup, "--yes") == services.SyncBusy.public_message
    assert _names(new_pc) == {"app.lock"}


# --- which folder ----------------------------------------------------------------------------


def _another_drive(pc: Fleet, monkeypatch: pytest.MonkeyPatch, *found: Path) -> Path:
    """A second Google Drive folder with the same files; the finder finds `found`, then it."""
    other = pc.google.parent.parent / "Drive của tôi" / "PersonalVault"
    copytree(pc.google, other)
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder(*found, other))
    return other


def test_the_kept_folder_comes_before_the_ones_found(
    new_pc: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _another_drive(new_pc, monkeypatch)
    write_sync_folder(new_pc.data, new_pc.google)
    (other / "PV-Backup" / new_pc.backup).unlink()
    assert new_pc.backup in {backup.name for backup in services.list_backups()}
    assert services.restore_backup(new_pc.backup, now=LATER)
    assert read_sync_folder(new_pc.data) == new_pc.google


def test_the_first_folder_found_that_holds_a_backup_is_used_when_the_kept_one_holds_none(
    new_pc: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    empty = new_pc.google.with_name("Empty")
    empty.mkdir()
    other = _another_drive(new_pc, monkeypatch, empty, new_pc.google.with_name("Not made"))
    write_sync_folder(new_pc.data, empty)
    assert services.restore_backup(new_pc.backup, now=LATER)
    assert read_sync_folder(new_pc.data) == other


def test_a_folder_found_in_a_forbidden_place_is_passed_over(
    new_pc: Fleet, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    other = _another_drive(new_pc, monkeypatch, new_pc.google)
    settings.IDEAVERSE_DIR = new_pc.google
    assert services.restore_backup(new_pc.backup, now=LATER)
    assert read_sync_folder(new_pc.data) == other


@pytest.mark.parametrize("state", ["gone", "unreadable", "the kept file"])
def test_a_kept_folder_that_cannot_be_read_stops_and_names_the_option(
    new_pc: Fleet, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    """Google Drive may only not be running: another folder is the owner's choice."""
    _another_drive(new_pc, monkeypatch)
    write_sync_folder(new_pc.data, new_pc.google)
    if state == "gone":
        rmtree(new_pc.google)
    elif state == "unreadable":
        make_unreadable(monkeypatch, new_pc.google / "PV-Backup")
    else:
        make_unreadable(monkeypatch, new_pc.data / SYNC_FOLDER_FILENAME)
        kept = new_pc.data / SYNC_FOLDER_FILENAME
        kept.unlink()
        kept.mkdir()
    for arguments in (("--list",), (new_pc.backup, "--yes")):
        assert _refused(*arguments) == UNREADABLE
    assert not new_pc.live.exists()


def test_no_folder_with_a_backup_says_what_to_do(
    new_pc: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder())
    assert _refused("--list") == NO_FOLDER
    assert _refused(new_pc.backup, "--yes") == NO_FOLDER
    empty = new_pc.google.with_name("Empty")
    empty.mkdir()
    assert _refused("--list", "--folder", str(empty)) == NO_FOLDER
    assert _names(new_pc) == {"app.lock"}


def test_the_named_folder_wins_and_is_then_kept(
    new_pc: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _another_drive(new_pc, monkeypatch, new_pc.google)
    gone = new_pc.google.with_name("Gone")
    write_sync_folder(new_pc.data, gone)
    for path in (new_pc.google / "PV-Backup").iterdir():
        path.unlink()
    assert new_pc.backup in _run("--list", "--folder", f'"{other}"')  # as Explorer copies it
    assert read_sync_folder(new_pc.data) == gone
    _run(new_pc.backup, "--yes", "--folder", str(other))
    assert read_sync_folder(new_pc.data) == other


@pytest.mark.parametrize(
    ("place", "error"),
    [
        ("empty", services.EmptyFolderPath),
        ("not full", services.NotFullPath),
        ("nowhere", services.FolderNotFound),
        ("a file", services.FolderIsFile),
        ("the data dir", services.FolderHoldsData),
        ("the vault", services.FolderInVault),
    ],
)
def test_a_named_folder_passes_the_same_checks_as_on_the_page(
    new_pc: Fleet, settings: Settings, place: str, error: type[services.SetupError]
) -> None:
    settings.IDEAVERSE_DIR = new_pc.google.with_name("Vault")
    settings.IDEAVERSE_DIR.mkdir()
    file = new_pc.google / "a file.txt"
    file.write_bytes(b"")
    named = {
        "empty": "",
        "not full": "PersonalVault",
        "nowhere": str(new_pc.google / "no" / "such"),
        "a file": str(file),
        "the data dir": str(new_pc.data),
        "the vault": str(settings.IDEAVERSE_DIR),
    }[place]
    for arguments in (("--list",), (new_pc.backup, "--yes")):
        assert _refused(*arguments, "--folder", named) == error.public_message
    assert _names(new_pc) == {"app.lock"}


def test_a_try_run_restores_from_no_folder_outside_its_stand_in_drive(
    new_pc: Fleet, settings: Settings
) -> None:
    settings.STAND_IN_DRIVE = new_pc.google.with_name("StandIn")
    refusal = "Bản chạy thử chỉ dùng được thư mục Google Drive giả của nó."
    for arguments in (("--list",), (new_pc.backup, "--yes")):
        assert _refused(*arguments, "--folder", str(new_pc.google)) == refusal
    assert _names(new_pc) == {"app.lock"}


def test_a_known_machine_refuses_a_named_folder(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _another_drive(fleet, monkeypatch)
    before = _files(fleet.data, fleet.google)
    for arguments in (("--list",), (fleet.backup, "--yes")):
        assert _refused(*arguments, "--folder", str(other)) == HAS_FOLDER
    assert _files(fleet.data, fleet.google) == before


def test_a_fixed_folder_stays_fixed(
    new_pc: Fleet, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = _another_drive(new_pc, monkeypatch)
    settings.SYNC_DIR = new_pc.google.with_name("Fixed")
    assert _refused("--list") == NO_FOLDER  # and never the one found
    settings.SYNC_DIR = new_pc.google
    fixed = services.FixedFolder.public_message
    assert _refused(new_pc.backup, "--yes", "--folder", str(other)) == fixed
    _run(new_pc.backup, "--yes", "--folder", str(new_pc.google))
    assert _names(new_pc) == {"app.lock", "vault.sqlite3"}


# --- what is said before "yes" ---------------------------------------------------------------


def _said(output: str) -> list[str]:
    known = (TAKES_OVER, SETS_ASIDE, WAIT_FOR_DRIVE, WAITING_LOST)
    return [line for line in output.splitlines() if line in known]


@pytest.mark.parametrize("arguments", [(), ("--yes",)], ids=["asks", "--yes"])
@pytest.mark.parametrize("state", ["none", "damaged", "no machine", "known", "another id"])
def test_the_command_says_what_will_happen_in_each_state(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, state: str, arguments: tuple[str, ...]
) -> None:
    if state == "none":
        fleet.live.unlink()
    elif state == "damaged":
        fleet.live.write_bytes(b"not a database " * 500)
    elif state != "known":
        with closing(sqlite3.connect(fleet.live)) as db, db:
            if state == "no machine":
                db.execute("DELETE FROM sync_machine")
            else:
                db.execute("UPDATE sync_machine SET machine_id = ?", [uuid4().hex])
    monkeypatch.setattr("builtins.input", lambda: "yes")

    output = _run(fleet.backup, *arguments)

    assert (
        _said(output)
        == {
            "none": [TAKES_OVER, WAIT_FOR_DRIVE],
            "damaged": [TAKES_OVER, SETS_ASIDE, WAIT_FOR_DRIVE],
            "no machine": [TAKES_OVER, SETS_ASIDE, WAIT_FOR_DRIVE],
            "known": [SETS_ASIDE],
            "another id": [TAKES_OVER, SETS_ASIDE],
        }[state]
    )
    assert "Đã khôi phục" in output


def test_no_leaves_a_damaged_database_where_it_is(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    fleet.live.write_bytes(b"not a database " * 500)
    before = _files(fleet.data, fleet.google)
    monkeypatch.setattr("builtins.input", lambda: "no")
    output = _run(fleet.backup)
    assert _said(output) == [TAKES_OVER, SETS_ASIDE, WAIT_FOR_DRIVE]
    assert "Đã hủy" in output
    assert _files(fleet.data, fleet.google) == before


# --- a bundle that waits in the old database -------------------------------------------------


@dataclass
class Waiting:
    """Bundle 3 carries `story` and never reached Drive; the newest backup holds it."""

    pc: Fleet
    newest: str
    data: bytes
    story: UUID

    @property
    def file(self) -> Path:
        return self.pc.google / "PV-Sync" / "desktop-000003.age"

    def damage(self, how: str) -> None:
        """A bad page inside the bundle reads as other bytes, without any error."""
        if how == "page":
            overwrite_pages(self.pc.live, OUTGOING_TABLE)
        else:
            garbage = b"\xff" * len(self.data)
            execute(self.pc.live, "UPDATE sync_outgoingbundle SET data = ?", garbage)

    def has_story(self) -> bool:
        sql = "SELECT count(*) FROM vault_entry WHERE id = ?"
        with closing(sqlite3.connect(self.pc.live)) as db:
            return bool(db.execute(sql, [self.story.hex]).fetchone()[0])


@pytest.fixture
def waiting(fleet: Fleet, monkeypatch: pytest.MonkeyPatch) -> Waiting:
    class Offline(adapters.SyncFolder):
        def write_new(self, name: str, data: bytes) -> None:
            raise OSError("Drive is not running")

    story = make_fiction("Truyện chờ gửi CANARY-PRIVATE")
    with monkeypatch.context() as patch:
        patch.setattr(adapters, "sync_folder", lambda: Offline(fleet.google / "PV-Sync"))
        with pytest.raises(services.SyncFolderFailed):
            services.push(now=LATER)
    save_test_db(fleet.live)
    data = bytes(OutgoingBundle.objects.get(sequence=3).data)
    return Waiting(fleet, Machine.objects.get().last_backup_name, data, story.pk)


both_ways = pytest.mark.parametrize("give_up", [(), ("--give-up",)], ids=["plain", "give-up"])
damages = pytest.mark.parametrize("damage", ["page", "content"])
LOST_THREE = (
    "Thiếu hoặc không đọc được gói đồng bộ của máy này: 000003. Google Drive đang tải hoặc thiếu "
    "file PV-Chia-khoa thì đợi rồi thử lại trước khi bỏ hẳn. Nếu các gói này đã mất hẳn, chạy lại "
    "lệnh với --give-up."
)


@damages
@both_ways
def test_the_newest_backup_holds_the_damaged_waiting_bundle_so_nothing_is_said(
    waiting: Waiting, damage: str, give_up: tuple[str, ...]
) -> None:
    waiting.damage(damage)
    before = _files(waiting.pc.google)
    assert _said(_run(waiting.newest, "--yes", *give_up)) == [SETS_ASIDE]
    assert waiting.has_story()
    assert _files(waiting.pc.google) == before
    # Never delivered, so the copy gives number 3 up: its records go again in the next bundle.
    assert _row(waiting.pc.live, "SELECT from_sequence FROM sync_giveup") == (3,)


@damages
def test_an_older_backup_refuses_and_says_that_waiting_for_drive_is_useless(
    waiting: Waiting, damage: str
) -> None:
    waiting.damage(damage)
    before = _files(waiting.pc.data, waiting.pc.google)
    assert _refused(waiting.pc.backup, "--yes") == (
        f"{LOST_THREE} Có một gói đang chờ gửi trong dữ liệu cũ không đọc được và chưa lên Google "
        "Drive: đợi cũng không có gói này."
    )
    assert _files(waiting.pc.data, waiting.pc.google) == before


@damages
def test_an_older_backup_that_gives_the_damaged_bundle_up_says_what_is_lost(
    waiting: Waiting, damage: str
) -> None:
    waiting.damage(damage)
    output = _run(waiting.pc.backup, "--yes", "--give-up")
    assert _said(output) == [SETS_ASIDE, WAITING_LOST]
    assert "Bỏ hẳn gói 000003" in output
    assert not waiting.has_story()
    assert not waiting.file.exists()


def test_a_damaged_waiting_bundle_that_did_reach_drive_is_not_lost(waiting: Waiting) -> None:
    """The app stopped between writing the file and forgetting the row."""
    waiting.file.write_bytes(waiting.data)
    waiting.damage("page")
    assert _said(_run(waiting.pc.backup, "--yes")) == [SETS_ASIDE]
    assert waiting.has_story()


def _damage_empty_waiting_table(pc: Fleet) -> None:
    """Nothing waits, as nearly always; nothing can tell that any more."""
    assert _row(pc.live, "SELECT count(*) FROM sync_outgoingbundle") == (0,)
    overwrite_pages(pc.live, OUTGOING_TABLE, OUTGOING_INDEXES)


def test_a_missing_bundle_that_may_have_been_delivered_is_worth_waiting_for(fleet: Fleet) -> None:
    """Bundle 2 was the last one sent, long ago; Drive has not downloaded it here yet."""
    delivered = fleet.google / "PV-Sync" / "desktop-000002.age"
    data = delivered.read_bytes()
    delivered.unlink()
    _damage_empty_waiting_table(fleet)
    assert _refused(fleet.backup, "--yes") == LOST_THREE.replace("000003", "000002")
    delivered.write_bytes(data)
    assert _said(_run(fleet.backup, "--yes")) == [SETS_ASIDE]


@both_ways
@pytest.mark.parametrize("has_file", [True, False], ids=["on Drive", "pruned"])
def test_a_backup_made_after_the_last_bundle_was_delivered_holds_it(
    fleet: Fleet, has_file: bool, give_up: tuple[str, ...]
) -> None:
    newest = services.backup_now(now=LATER)
    save_test_db(fleet.live)
    if not has_file:
        (fleet.google / "PV-Sync" / "desktop-000002.age").unlink()
    _damage_empty_waiting_table(fleet)
    assert _said(_run(newest, "--yes", *give_up)) == [SETS_ASIDE]


def test_a_damaged_waiting_bundle_without_any_number_is_still_said(waiting: Waiting) -> None:
    execute(waiting.pc.live, "UPDATE sync_machine SET sequence = 0")
    overwrite_pages(waiting.pc.live, OUTGOING_TABLE, OUTGOING_INDEXES)
    assert _said(_run(waiting.newest, "--yes")) == [SETS_ASIDE, WAITING_LOST]


def test_a_file_drive_still_downloads_is_worth_waiting_for(waiting: Waiting) -> None:
    waiting.file.write_bytes(b"half a file")
    waiting.damage("page")
    assert _refused(waiting.pc.backup, "--yes") == LOST_THREE


def test_a_whole_waiting_bundle_is_delivered(waiting: Waiting) -> None:
    assert _said(_run(waiting.pc.backup, "--yes")) == [SETS_ASIDE]
    assert waiting.file.read_bytes() == waiting.data
    assert waiting.has_story()


def _sealed(payload: dict[str, object]) -> bytes:
    return adapters.seal(gzip.compress(json.dumps(payload).encode()), SECRET)


@both_ways
def test_a_waiting_bundle_never_goes_to_drive_under_another_number(
    waiting: Waiting, give_up: tuple[str, ...]
) -> None:
    execute(waiting.pc.live, "UPDATE sync_outgoingbundle SET sequence = 7")
    before = _files(waiting.pc.google)
    if give_up:
        _run(waiting.newest, "--yes", *give_up)
    else:
        assert "từ 000004 trở đi" in _refused(waiting.newest, "--yes")
    assert _files(waiting.pc.google) == before


@pytest.mark.parametrize("machine", ["laptop", "a format of tomorrow"])
def test_a_waiting_bundle_that_is_not_known_to_be_ours_is_not_sent(
    waiting: Waiting, machine: str
) -> None:
    if machine == "laptop":
        data = bundle.make_bundle([], machine="laptop", sequence=3, now=LATER, secret=SECRET)
    else:
        data = _sealed({"format": bundle.FORMAT, "version": bundle.VERSION + 1})
    execute(waiting.pc.live, "UPDATE sync_outgoingbundle SET data = ?", data)
    before = _files(waiting.pc.google)
    refused = _refused(waiting.pc.backup, "--yes")
    if machine == "laptop":
        assert "000003" in refused
    else:
        assert refused == services.NewerOwnBundle.public_message
    assert _files(waiting.pc.google) == before


# --- a known machine whose folder cannot be used ---------------------------------------------


def _lose_folder(pc: Fleet, monkeypatch: pytest.MonkeyPatch, state: str) -> Path:
    """Another folder with the same files; the kept one cannot be used."""
    other = _another_drive(pc, monkeypatch)
    if state == "gone":
        rmtree(pc.google)
    elif state == "none kept":
        (pc.data / SYNC_FOLDER_FILENAME).unlink()
    elif state == "bundles unreadable":
        make_unreadable(monkeypatch, pc.google / "PV-Sync")
    else:
        make_unreadable(monkeypatch, pc.google / "PV-Backup")
    return other


unusable = pytest.mark.parametrize(
    "state", ["gone", "none kept", "backups unreadable", "bundles unreadable"]
)


@unusable
def test_a_known_machine_without_its_folder_names_the_option(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    _lose_folder(fleet, monkeypatch, state)
    before = _files(fleet.data)
    for arguments in (("--list",), (fleet.backup, "--yes")):
        assert _refused(*arguments) == UNREADABLE
    assert _files(fleet.data) == before


@unusable
def test_a_known_machine_without_its_folder_restores_from_the_named_one(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, state: str
) -> None:
    other = _lose_folder(fleet, monkeypatch, state)
    before = _files(fleet.data)
    listed = _run("--list", "--folder", str(other))
    assert fleet.backup in listed
    assert fleet.laptop_backup not in listed
    assert _files(fleet.data) == before
    assert _said(_run(fleet.backup, "--yes", "--folder", str(other))) == [SETS_ASIDE]
    assert read_sync_folder(fleet.data) == other
    assert _row(fleet.live, "SELECT name FROM sync_machine") == ("desktop",)


@pytest.mark.parametrize("state", ["gone", "none kept"])
@pytest.mark.parametrize("spoil", ["another id", "no identity", "no backup", "the laptop's", "key"])
def test_a_named_folder_that_is_not_this_machines_is_neither_kept_nor_written(
    waiting: Waiting, monkeypatch: pytest.MonkeyPatch, keys: FakeKeys, state: str, spoil: str
) -> None:
    fleet = waiting.pc
    other = _lose_folder(fleet, monkeypatch, state)
    fleet.google = other
    name, message = fleet.backup, NOT_LISTED
    if spoil == "another id":
        _change_identity(fleet)
        message = services.NotThisMachineFolder.public_message
    elif spoil == "no identity":
        _drop_identity(fleet)
        message = NO_IDENTITY
    elif spoil == "no backup":
        (other / "PV-Backup" / name).unlink()
    elif spoil == "the laptop's":
        name = fleet.laptop_backup
    else:
        _drop_keys(fleet)
        keys.stored = None
        message = NO_KEYS_KNOWN
    before = _files(fleet.data, other)

    assert _refused(name, "--yes", "--folder", str(other)) == message

    assert _files(fleet.data, other) == before


def test_a_forbidden_kept_folder_can_be_replaced_by_the_named_one(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, settings: Settings
) -> None:
    other = _another_drive(fleet, monkeypatch)
    settings.IDEAVERSE_DIR = fleet.google
    assert _refused("--list") == UNREADABLE
    _run(fleet.backup, "--yes", "--folder", str(other))
    assert read_sync_folder(fleet.data) == other


# --- keys ------------------------------------------------------------------------------------


def test_a_known_machine_without_a_key_is_not_sent_to_a_button_it_does_not_have(
    fleet: Fleet, keys: FakeKeys
) -> None:
    _drop_keys(fleet)
    keys.stored = None
    assert _refused(fleet.backup, "--yes") == NO_KEYS_KNOWN


KEYS_INCOMPLETE = "Chưa đọc được hết các file PV-Chia-khoa. Đợi Google Drive tải xong rồi thử lại."


def _delay_a_key_file(pc: Fleet, monkeypatch: pytest.MonkeyPatch) -> None:
    """A second key file is listed, but Google Drive has not downloaded it yet."""
    late = pc.google / "PV-Chia-khoa-20261222-ZZZZZZZZ.txt"
    late.write_text("later", encoding="utf-8")
    real_read = Path.read_text

    def read_text(self: Path, encoding: str | None = None) -> str:
        if self == late:
            raise OSError(362, "The cloud file provider is not running")
        return real_read(self, encoding=encoding)

    monkeypatch.setattr(Path, "read_text", read_text)


def test_a_key_file_not_downloaded_yet_stops_a_new_computer(
    new_pc: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The bundle it would open could be the one that tells the copy is outdated."""
    with monkeypatch.context() as patch:
        _delay_a_key_file(new_pc, patch)
        assert _refused(new_pc.backup, "--yes") == KEYS_INCOMPLETE
    assert not new_pc.live.exists()
    _run(new_pc.backup, "--yes")


def test_a_key_file_not_downloaded_yet_stops_a_known_machine_without_its_own_keys(
    waiting: Waiting, monkeypatch: pytest.MonkeyPatch, keys: FakeKeys
) -> None:
    """Its waiting bundle may be sealed with the missing key: whole, not damaged."""
    fleet = waiting.pc
    with monkeypatch.context() as patch:
        _delay_a_key_file(fleet, patch)
        before = _files(fleet.data, fleet.google)
        stored, keys.stored = keys.stored, None
        assert _refused(fleet.backup, "--yes") == KEYS_INCOMPLETE
        assert _files(fleet.data, fleet.google) == before
        keys.stored = stored
        assert _said(_run(fleet.backup, "--yes")) == [SETS_ASIDE]  # its own keys are enough


# --- the files on this computer --------------------------------------------------------------


@pytest.mark.parametrize("reason", ["no folder", "locked"])
def test_a_copy_left_by_a_crash_goes_even_when_the_restore_is_refused(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, reason: str
) -> None:
    left = fleet.data / "pv-restore-1234abcd"
    left.mkdir()
    (left / "copy.sqlite3").write_bytes(b"plain copy")
    os.utime(left, (0, 0))
    if reason == "locked":
        with held_without_sharing(fleet.live):
            assert _refused(fleet.backup, "--yes") == LOCKED
    else:
        fleet.live.unlink()
        (fleet.data / SYNC_FOLDER_FILENAME).unlink()
        monkeypatch.setattr(adapters, "drive_finder", FakeDriveFinder())
        assert _refused(fleet.backup, "--yes") == NO_FOLDER
    assert not left.exists()


@pytest.mark.parametrize("suffix", ["-wal", "-shm"])
def test_a_file_beside_the_database_that_cannot_move_puts_everything_back(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch, suffix: str
) -> None:
    """SQLite would replay an old -wal into the restored file."""
    stuck = fleet.live.with_name(fleet.live.name + suffix)
    fleet.live.with_name(fleet.live.name + "-wal").write_bytes(b"")
    stuck.write_bytes(b"")
    before = _files(fleet.data)
    real_rename = Path.rename

    def rename(self: Path, target: Path) -> Path:
        if self == stuck:
            raise PermissionError("held")
        return real_rename(self, target)

    monkeypatch.setattr(Path, "rename", rename)
    make_unreadable(monkeypatch, stuck)  # and the yes/no checks say it is not there
    assert "Không thay được cơ sở dữ liệu" in _refused(fleet.backup, "--yes")
    monkeypatch.undo()
    assert _files(fleet.data) == before


def test_a_wal_whose_metadata_cannot_be_read_still_moves_aside(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    wal = fleet.live.with_name(fleet.live.name + "-wal")
    wal.write_bytes(b"")
    with monkeypatch.context() as patch:
        make_unreadable(patch, wal)
        _run(fleet.backup, "--yes")
    assert not wal.exists()


def test_a_before_restore_file_that_cannot_be_checked_stops_the_restore(
    fleet: Fleet, monkeypatch: pytest.MonkeyPatch
) -> None:
    copy = fleet.data / "copy.sqlite3"
    copy.write_bytes(b"checked copy")
    before = _files(fleet.data)
    with monkeypatch.context() as patch:
        aside = fleet.data / "vault.sqlite3.before-restore-1"
        make_unreadable(patch, aside)
        with pytest.raises(PermissionError):
            adapters.install_restore(copy, stamp="1")
    assert _files(fleet.data) == before
