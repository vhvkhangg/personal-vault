"""Turning sync on, machine names, key checks, and admin status (docs/modules/sync.md →
The key (S5a) and Slice 2)."""

from __future__ import annotations

import logging
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from django.core.management import CommandError, call_command
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.media.models import Media
from apps.media.services import add_media
from apps.media.tests.factories import picture_bytes, upload
from apps.sync import adapters, bundle, selectors, services
from apps.sync import keys as sync_keys
from apps.sync.models import Machine, ProblemKind, SyncProblem
from apps.sync.tests.fakes import FakeKeys, FakePower, files_under, make_unreadable
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

NOW = datetime(2026, 12, 22, 8, 30, 0, tzinfo=UTC)
KEY_1 = "pv1-20261222083000-AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA"
KEY_2 = "pv1-20261222083500-BBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBBB"


def _write_machine_file(drive: Path, machine: str, *, secret: str = KEY_1) -> None:
    drive.mkdir(parents=True, exist_ok=True)
    (drive / bundle.machine_file_name(machine)).write_bytes(
        bundle.make_machine_file(machine=machine, machine_id=uuid4(), secret=secret)
    )


def _write_key_file(base: Path, key: str = KEY_1) -> Path:
    return adapters.write_key_file(base, sync_keys.key_file_name(key), sync_keys.key_file_text(key))


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["desktop", "laptop", "may-2", "a" * 20])
def test_a_machine_name_is_short_plain_text(name: str) -> None:
    assert services.set_machine_name(name).name == name


@pytest.mark.django_db
@pytest.mark.parametrize("name", ["", "Desktop", "máy bàn", "may ban", "a" * 21, "x/y"])
def test_other_machine_names_are_refused(name: str) -> None:
    with pytest.raises(services.InvalidMachineName):
        services.set_machine_name(name)
    assert not Machine.objects.exists()


@pytest.mark.django_db
def test_the_name_changes_only_before_a_bundle_was_sent() -> None:
    services.set_machine_name("desktop")
    assert services.set_machine_name("may-ban").name == "may-ban"
    Machine.objects.update(sequence=1)
    with pytest.raises(services.MachineNameLocked):
        services.set_machine_name("laptop")
    services.set_machine_name("may-ban")
    assert Machine.objects.count() == 1


@pytest.mark.django_db
def test_turn_on_first_machine_makes_key_and_file_without_prompt(
    keys: FakeKeys,
    drive: Path,
    capsys: pytest.CaptureFixture[str],
    caplog: pytest.LogCaptureFixture,
) -> None:
    with caplog.at_level(logging.DEBUG):
        call_command("sync_setup", "--name", "desktop")

    machine = Machine.objects.get()
    assert machine.name == "desktop"
    stored = keys.get()
    assert stored is not None
    assert sync_keys.KEY.fullmatch(stored)
    [key_file] = list(drive.parent.glob("PV-Chia-khoa*.txt"))
    assert sync_keys.keys_in_file(key_file.read_text(encoding="utf-8")) == [stored]
    assert not drive.exists()  # identity file claimed at first sync, not turn-on
    out = capsys.readouterr()
    assert out.out.strip() == "Đã bật đồng bộ cho máy “desktop”."
    assert stored not in out.out + out.err
    assert stored not in caplog.text


@pytest.mark.django_db
def test_turn_on_second_machine_takes_existing_key_file_and_makes_none(
    keys: FakeKeys, drive: Path
) -> None:
    _write_key_file(drive.parent, KEY_1)
    _write_machine_file(drive, "desktop-111111", secret=KEY_1)

    machine = services.turn_on(name="laptop", now=NOW)
    assert machine.name == "laptop"
    assert keys.get() == KEY_1
    assert [p.name for p in drive.parent.glob("PV-Chia-khoa*.txt")] == [
        sync_keys.key_file_name(KEY_1)
    ]


@pytest.mark.django_db
@pytest.mark.parametrize(
    "relative",
    [
        "PV-Sync/laptop.machine.age",
        "PV-Backup/laptop-20261222-090000.bak.age",
        "PV-Media/keys/01900000-0000-7000-8000-000000000001.age",
    ],
)
def test_turn_on_refuses_when_data_exists_without_key_file(
    keys: FakeKeys, drive: Path, relative: str
) -> None:
    existing = drive.parent / relative
    existing.parent.mkdir(parents=True, exist_ok=True)
    existing.write_bytes(b"sealed data")

    with pytest.raises(services.KeyNotFoundYet) as exc:
        services.turn_on(name="desktop", now=NOW)
    assert exc.value.public_message == (
        "Thư mục đồng bộ đã có dữ liệu nhưng chưa thấy chìa khóa. Google Drive đang tải "
        "thì đợi một lát rồi bấm lại; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia "
        "vào thư mục này."
    )
    assert keys.get() is None
    assert not Machine.objects.exists()
    assert list(drive.parent.glob("PV-Chia-khoa*.txt")) == []


@pytest.mark.django_db
def test_turn_on_refuses_when_keys_do_not_open_other_machine_identity(
    keys: FakeKeys, drive: Path
) -> None:
    _write_key_file(drive.parent, KEY_2)
    _write_machine_file(drive, "laptop", secret=KEY_1)

    with pytest.raises(services.OtherMachinePassphrase) as exc:
        services.turn_on(name="desktop", now=NOW)
    assert exc.value.public_message == (
        "Chưa mở được dữ liệu của máy kia bằng các chìa khóa đang có. Google Drive đang "
        "tải thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư "
        "mục đồng bộ."
    )
    assert KEY_2 not in exc.value.public_message
    assert keys.get() is None
    assert not Machine.objects.exists()
    assert [p.name for p in drive.iterdir()] == ["laptop.machine.age"]


@pytest.mark.django_db
def test_turn_on_refuses_when_identity_file_or_folder_is_unreadable(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_key_file(drive.parent, KEY_1)
    _write_machine_file(drive, "laptop", secret=KEY_1)

    class UnreadableFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            raise OSError("Drive placeholder not downloaded")

    monkeypatch.setattr(adapters, "SyncFolder", UnreadableFolder)
    with pytest.raises(services.FolderUnreadable) as exc:
        services.turn_on(name="desktop", now=NOW)
    assert exc.value.public_message == (
        "Chưa đọc được file của máy “laptop” trong thư mục đồng bộ. "
        "Đợi Google Drive tải xong rồi bấm lại; chưa lưu gì."
    )
    assert keys.get() is None
    assert not Machine.objects.exists()


@pytest.mark.django_db
@pytest.mark.parametrize("unreadable", ["", "laptop.machine.age"])
def test_turn_on_with_a_known_key_refuses_when_pv_sync_cannot_be_read(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch, unreadable: str
) -> None:
    # The ring already holds the key; PV-Sync itself, or one identity file's metadata,
    # fails to read for a moment: never mistaken for an empty folder.
    keys.set(KEY_1)
    _write_key_file(drive.parent, KEY_1)
    _write_machine_file(drive, "laptop", secret=KEY_1)
    before = files_under(drive.parent)
    make_unreadable(monkeypatch, drive / unreadable if unreadable else drive)

    with pytest.raises(services.FolderUnreadable):
        services.turn_on(name="desktop", now=NOW)
    assert not Machine.objects.exists()
    assert keys.get() == KEY_1
    assert files_under(drive.parent) == before


@pytest.mark.django_db
def test_turn_on_refused_writes_nothing_anywhere(
    keys: FakeKeys, tmp_path: Path, settings: Settings
) -> None:
    # No SYNC_DIR -> NoSyncFolder, nothing written.
    settings.SYNC_DIR = None
    with pytest.raises(services.NoSyncFolder):
        services.turn_on(name="desktop", now=NOW)
    assert keys.get() is None
    assert not Machine.objects.exists()

    # Invalid name -> InvalidMachineName, no key file created in SYNC_DIR.
    base = tmp_path / "wrong-folder"
    settings.SYNC_DIR = base
    with pytest.raises(services.InvalidMachineName):
        services.turn_on(name="Bad Name", now=NOW)
    assert not base.exists()
    assert keys.get() is None
    assert not Machine.objects.exists()

    # Blocked SYNC_DIR (a file, not a directory) -> FolderUnreadable, nothing written.
    blocked = tmp_path / "blocked"
    blocked.write_text("not a dir", encoding="utf-8")
    settings.SYNC_DIR = blocked
    with pytest.raises(services.FolderUnreadable):
        services.turn_on(name="desktop", now=NOW)
    assert keys.get() is None
    assert not Machine.objects.exists()


@pytest.mark.django_db
def test_turn_on_twice_keeps_same_machine_name_and_key(keys: FakeKeys, drive: Path) -> None:
    first = services.turn_on(name="desktop", now=NOW)
    first_key = keys.get()
    assert first_key is not None
    files_before = sorted(p.name for p in drive.parent.glob("PV-Chia-khoa*.txt"))

    second = services.turn_on(name="other-name", now=NOW)
    assert (second.pk, second.name, second.machine_id) == (
        first.pk,
        "desktop",
        first.machine_id,
    )
    assert keys.get() == first_key
    assert sorted(p.name for p in drive.parent.glob("PV-Chia-khoa*.txt")) == files_before
    assert Machine.objects.count() == 1


@pytest.mark.django_db
@pytest.mark.parametrize(("battery", "prefix"), [(True, "laptop"), (False, "desktop")])
def test_proposed_name_uses_battery_status_and_machine_id_hex(
    keys: FakeKeys,
    drive: Path,
    monkeypatch: pytest.MonkeyPatch,
    battery: bool,
    prefix: str,
) -> None:
    fixed = UUID("7f3a9c12-3456-4789-abcd-ef0123456789")
    monkeypatch.setattr(adapters, "power", FakePower(battery=battery))
    monkeypatch.setattr("apps.sync.services.setup.uuid.uuid4", lambda: fixed)

    machine = services.turn_on(name=None, now=NOW)
    assert machine.machine_id == fixed
    assert machine.name == f"{prefix}-7f3a9c"


@pytest.mark.django_db
def test_proposed_name_extends_to_8_then_10_hex_when_claimed(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fixed = UUID("7f3a9c12-3456-4789-abcd-ef0123456789")
    monkeypatch.setattr(adapters, "power", FakePower(battery=True))
    monkeypatch.setattr("apps.sync.services.setup.uuid.uuid4", lambda: fixed)
    _write_key_file(drive.parent, KEY_1)
    _write_machine_file(drive, "laptop-7f3a9c", secret=KEY_1)

    machine = services.turn_on(name=None, now=NOW)
    assert machine.machine_id == fixed
    assert machine.name == "laptop-7f3a9c12"

    # If 8 hex is also claimed, takes 10 hex; if 10 hex is also claimed, stays at 10 hex.
    Machine.objects.all().delete()
    keys.stored = None
    _write_machine_file(drive, "laptop-7f3a9c12", secret=KEY_1)
    machine = services.turn_on(name=None, now=NOW)
    assert machine.name == "laptop-7f3a9c1234"

    Machine.objects.all().delete()
    keys.stored = None
    _write_machine_file(drive, "laptop-7f3a9c1234", secret=KEY_1)
    machine = services.turn_on(name=None, now=NOW)
    assert machine.name == "laptop-7f3a9c1234"


@pytest.mark.django_db
def test_sync_setup_has_no_passphrase_only_option_and_honours_name(
    keys: FakeKeys, drive: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    with pytest.raises(CommandError, match="unrecognized arguments: --passphrase-only"):
        call_command("sync_setup", "--passphrase-only")
    call_command("sync_setup", "--name", "may-chinh")
    assert Machine.objects.get().name == "may-chinh"
    assert capsys.readouterr().out.strip() == "Đã bật đồng bộ cho máy “may-chinh”."


@pytest.mark.django_db
def test_sync_setup_command_reports_refused_turn_on_as_command_error(
    keys: FakeKeys, drive: Path
) -> None:
    existing = drive / "laptop.machine.age"
    existing.parent.mkdir(parents=True)
    existing.write_bytes(b"sealed")
    with pytest.raises(CommandError, match="chưa thấy chìa khóa"):
        call_command("sync_setup")
    assert not Machine.objects.exists()
    assert keys.get() is None


@pytest.mark.django_db
def test_turn_on_refuses_when_key_file_cannot_be_written_and_saves_nothing(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def refuse_write(base: Path, name: str, text: str) -> Path:
        raise PermissionError("read-only folder")

    monkeypatch.setattr(adapters, "write_key_file", refuse_write)
    with pytest.raises(services.SyncFolderFailed):
        services.turn_on(name="desktop", now=NOW)
    assert not Machine.objects.exists()
    assert keys.get() is None


@pytest.mark.django_db
def test_turn_on_refuses_when_key_file_readback_does_not_hold_key(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    def write_corrupt(path: Path, data: bytes, *, base: Path) -> None:
        path.write_bytes(b"corrupted on disk without key")

    monkeypatch.setattr(adapters, "write_new_file", write_corrupt)
    with pytest.raises(services.SyncFolderFailed):
        services.turn_on(name="desktop", now=NOW)
    assert not Machine.objects.exists()
    assert keys.get() is None


@pytest.mark.django_db
def test_turn_on_with_only_old_passphrase_and_empty_folder_makes_new_key(
    keys: FakeKeys, drive: Path
) -> None:
    legacy = "old passphrase line"
    keys.set(legacy)

    machine = services.turn_on(name="desktop", now=NOW)
    assert machine.name == "desktop"
    [written] = list(drive.parent.glob("PV-Chia-khoa*.txt"))
    [new_key] = sync_keys.keys_in_file(written.read_text(encoding="utf-8"))
    assert keys.get() == sync_keys.ring_text([legacy, new_key])
    loaded = services.load_keys()
    assert loaded == services.Keys(ring=sync_keys.ring_text([legacy, new_key]), sealing=new_key)


@pytest.mark.django_db
def test_turn_on_with_only_old_passphrase_and_data_refuses_even_if_it_opens_identity(
    keys: FakeKeys, drive: Path
) -> None:
    legacy = "old passphrase line"
    keys.set(legacy)
    _write_machine_file(drive, "laptop", secret=legacy)

    with pytest.raises(services.KeyNotFoundYet):
        services.turn_on(name="desktop", now=NOW)
    assert not Machine.objects.exists()
    assert keys.get() == legacy
    assert list(drive.parent.glob("PV-Chia-khoa*.txt")) == []


@pytest.mark.django_db
def test_turn_on_refuses_on_read_error_below_pv_backup(
    keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    nested = drive.parent / adapters.BACKUP_FOLDER_NAME / "sub"
    nested.mkdir(parents=True)
    real_stat = Path.stat

    def guarded_stat(self: Path, *, follow_symlinks: bool = True) -> object:
        if self == nested:
            raise PermissionError("access denied below PV-Backup")
        return real_stat(self, follow_symlinks=follow_symlinks)

    monkeypatch.setattr(Path, "stat", guarded_stat)
    with pytest.raises(services.FolderUnreadable):
        services.turn_on(name="desktop", now=NOW)
    assert not Machine.objects.exists()
    assert keys.get() is None
    assert list(drive.parent.glob("PV-Chia-khoa*.txt")) == []


@pytest.mark.django_db
@pytest.mark.parametrize("raw", [b"", b"\xff\xfe\x00\x80"])
def test_turn_on_refuses_when_key_file_is_empty_or_non_utf8(
    keys: FakeKeys, drive: Path, raw: bytes
) -> None:
    drive.parent.mkdir(parents=True, exist_ok=True)
    broken = drive.parent / "PV-Chia-khoa-20261222-ABCDEFGH.txt"
    broken.write_bytes(raw)

    with pytest.raises(services.KeyNotFoundYet):
        services.turn_on(name="desktop", now=NOW)
    assert not Machine.objects.exists()
    assert keys.get() is None
    assert [p.name for p in drive.parent.glob("PV-Chia-khoa*.txt")] == [broken.name]


@pytest.mark.django_db
def test_key_text_only_counts_generated_key_in_this_machines_ring(
    keys: FakeKeys, drive: Path
) -> None:
    # A second machine not yet turned on sees key files in Drive, not in its own ring.
    _write_key_file(drive.parent, KEY_1)
    not_here = "có trong thư mục đồng bộ, chưa có ở máy này (app tự lấy ở lần đồng bộ tới)"
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).key_text == not_here

    # A legacy non-generated passphrase line alone does not count either.
    keys.set("old passphrase line")
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).key_text == not_here

    # Turning on stores the generated key in this machine's ring.
    services.turn_on(name="laptop", now=NOW)
    both = "có ở máy này và trong thư mục đồng bộ"
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).key_text == both
    client = make_owner_client()
    unlock(client)
    assert f"Chìa khóa: {both}" in client.get("/admin/sync/machine/").content.decode()


@pytest.mark.django_db
def test_admin_shows_key_status_and_never_exposes_key(keys: FakeKeys, drive: Path) -> None:
    client = make_owner_client()
    assert client.get("/admin/sync/machine/").status_code == 302  # PUBLIC -> PIN
    unlock(client)

    before = client.get("/admin/sync/machine/").content.decode()
    assert 'value="Bật đồng bộ"' in before
    assert "passphrase" not in before.casefold()
    assert "sync_setup" not in before

    services.turn_on(name="desktop", now=NOW)
    stored = keys.get()
    assert stored is not None
    make_fiction()

    after = client.get("/admin/sync/machine/").content.decode()
    assert "desktop" in after
    assert "Chìa khóa: có ở máy này" in after
    assert stored not in after
    assert "passphrase" not in after.casefold()
    assert "sync_setup" not in after
    assert client.get("/admin/sync/machine/add/").status_code == 403


@pytest.mark.django_db
def test_decomposed_accents_in_legacy_ring_line_still_open(
    keys: FakeKeys, real_cipher: None
) -> None:
    import unicodedata

    legacy = "một câu thật dài để thử"
    sealed = adapters.seal(b"thu", unicodedata.normalize("NFD", legacy))
    assert adapters.unseal(sealed, unicodedata.normalize("NFC", legacy)) == b"thu"


@pytest.mark.django_db
def test_public_mode_counts_no_waiting_change(keys: FakeKeys) -> None:
    make_fiction()
    assert selectors.machine_status(mode=PrivacyMode.PUBLIC).waiting == 0
    assert selectors.machine_status(mode=PrivacyMode.PRIVATE).waiting > 0


def test_development_never_uses_the_real_key_entry() -> None:
    from django.conf import settings

    assert settings.SYNC_KEY_SERVICE != "PersonalVault"
    dev = (Path(__file__).resolve().parents[3] / "config/settings/dev.py").read_text("utf-8")
    assert 'SYNC_KEY_SERVICE = "PersonalVault-dev"' in dev


@pytest.mark.django_db(transaction=True)
def test_services_refuse_sealing_when_peer_identity_does_not_open_then_recover(
    keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings
) -> None:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    _write_machine_file(drive, "laptop", secret=KEY_1)
    services.set_machine_name("desktop")
    keys.set(KEY_2)
    story = make_fiction("Truyện thử khóa khác")
    backup_dir = drive.parent / "PV-Backup"
    media_dir = drive.parent / "PV-Media"

    # sync_now writes neither desktop.machine.age nor any bundle, and records OTHER_PASSPHRASE.
    with pytest.raises(services.SyncError):
        services.sync_now(now=NOW)
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE

    # backup_now writes neither identity nor backup file.
    with pytest.raises(services.BackupError):
        services.backup_now(now=NOW)
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
    assert not backup_dir.exists() or list(backup_dir.iterdir()) == []
    assert Machine.objects.get().backup_problem != ""

    # First sealed image writes neither key nor image file.
    with pytest.raises(services.SyncError):
        add_media(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=picture_bytes())],
            private=False,
            now=NOW,
        )
    assert not media_dir.exists() or not list(media_dir.rglob("*"))
    assert not Media.objects.exists()
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]

    # Once laptop's key file arrives in the base folder, sync, backup and media upload succeed.
    _write_key_file(drive.parent, KEY_1)
    result = services.sync_now(now=NOW)
    assert result.sent == 1
    assert sorted(p.name for p in drive.iterdir()) == [
        "desktop-000001.age",
        "desktop.machine.age",
        "laptop.machine.age",
    ]
    assert not SyncProblem.objects.exists()
    assert services.backup_now(now=NOW).startswith("desktop-")
    assert (
        len(
            add_media(
                story.pk,
                mode=PrivacyMode.PRIVATE,
                files=[upload(data=picture_bytes())],
                private=False,
                now=NOW,
            )
        )
        == 1
    )


@pytest.mark.django_db
def test_first_image_refuses_when_own_identity_file_does_not_open(
    keys: FakeKeys, drive: Path
) -> None:
    machine = services.set_machine_name("desktop")
    drive.mkdir(parents=True, exist_ok=True)
    (drive / bundle.machine_file_name(machine.name)).write_bytes(
        bundle.make_machine_file(machine=machine.name, machine_id=machine.machine_id, secret=KEY_1)
    )
    keys.set(KEY_2)
    story = make_fiction("Truyện thử ảnh đầu")
    media_dir = drive.parent / "PV-Media"

    with pytest.raises(services.PassphraseChanged):
        add_media(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=picture_bytes())],
            private=False,
            now=NOW,
        )
    assert not media_dir.exists() or not list(media_dir.rglob("*"))
    assert not Media.objects.exists()

    # Once KEY_1's file arrives, sealing recovers automatically.
    _write_key_file(drive.parent, KEY_1)
    assert (
        len(
            add_media(
                story.pk,
                mode=PrivacyMode.PRIVATE,
                files=[upload(data=picture_bytes())],
                private=False,
                now=NOW,
            )
        )
        == 1
    )


@pytest.mark.django_db(transaction=True)
def test_services_refuse_sealing_when_peer_identity_file_is_unreadable(
    keys: FakeKeys,
    drive: Path,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    settings.DATA_DIR = tmp_path / "data"
    settings.DATA_DIR.mkdir()
    _write_machine_file(drive, "laptop", secret=KEY_1)
    services.set_machine_name("desktop")
    keys.set(KEY_1)
    story = make_fiction("Truyện thử peer chưa đọc được")
    backup_dir = drive.parent / "PV-Backup"
    media_dir = drive.parent / "PV-Media"
    expected = (
        "Chưa mở được dữ liệu của máy kia bằng các chìa khóa đang có. Google Drive đang "
        "tải thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư "
        "mục đồng bộ."
    )

    class UnreadablePeerFolder(adapters.SyncFolder):
        def read(self, name: str) -> bytes:
            raise OSError("Drive placeholder not downloaded")

    monkeypatch.setattr(adapters, "sync_folder", lambda: UnreadablePeerFolder(drive))

    with pytest.raises(services.SyncError) as sync_exc:
        services.sync_now(now=NOW)
    assert sync_exc.value.public_message == expected
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE

    SyncProblem.objects.all().delete()
    assert services.pull(now=NOW) == 0
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE

    with pytest.raises(services.BackupError) as backup_exc:
        services.backup_now(now=NOW)
    assert str(backup_exc.value) == expected
    assert not backup_dir.exists() or list(backup_dir.iterdir()) == []
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]

    SyncProblem.objects.all().delete()
    with pytest.raises(services.SyncError) as media_exc:
        add_media(
            story.pk,
            mode=PrivacyMode.PRIVATE,
            files=[upload(data=picture_bytes())],
            private=False,
            now=NOW,
        )
    assert media_exc.value.public_message == expected
    assert SyncProblem.objects.get(machine="laptop").kind == ProblemKind.OTHER_PASSPHRASE
    assert not media_dir.exists() or not list(media_dir.rglob("*"))
    assert not Media.objects.exists()
    assert sorted(p.name for p in drive.iterdir()) == ["laptop.machine.age"]
