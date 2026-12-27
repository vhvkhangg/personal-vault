"""Machine names already used by an identity file, a bundle or a backup in the sync folder
(docs/modules/sync.md → Turning on from the page (S5b) → Turning on and the name)."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path
from uuid import UUID, uuid4

import pytest
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, backups, bundle, services
from apps.sync.models import Machine, ProblemKind, ReceivedBundle, SyncProblem
from apps.sync.tests.damage import save_test_db
from apps.sync.tests.fakes import FakeKeys, files_under, key_at, make_unreadable
from apps.sync.tests.laptop import TwoMachines

NOW = datetime(2026, 12, 22, 8, 30, tzinfo=UTC)
KEY = key_at(30)

pytestmark = pytest.mark.django_db


def _write_key(base: Path, key: str = KEY) -> None:
    base.mkdir(parents=True, exist_ok=True)
    adapters.write_key_file(base, key)


def _place_artifact(base: Path, name: str, *, kind: str, secret: str = KEY) -> Path:
    """Put one file of `name` in `base`: an identity file, a bundle or a backup."""
    if kind == "identity":
        path = base / adapters.FOLDER_NAME / bundle.machine_file_name(name)
        data = bundle.make_machine_file(machine=name, machine_id=uuid4(), secret=secret)
    elif kind == "bundle":
        path = base / adapters.FOLDER_NAME / bundle.bundle_file_name(name, 1)
        data = bundle.make_bundle([], machine=name, sequence=1, now=NOW, secret=secret)
    elif kind == "backup":
        path = base / adapters.BACKUP_FOLDER_NAME / backups.backup_name(name, NOW)
        data = b"sealed-backup"
    else:
        raise AssertionError(kind)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(data)
    return path


@pytest.mark.parametrize("kind", ["identity", "bundle", "backup"])
def test_a_used_name_is_refused_at_turning_on_and_renaming_and_never_proposed(
    keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch, kind: str
) -> None:
    _write_key(google)
    _place_artifact(google, "desktop", kind=kind)
    _place_artifact(google, "desktop-7f3a9c", kind=kind)

    fixed = UUID("7f3a9c12-3456-4789-abcd-ef0123456789")
    monkeypatch.setattr("apps.sync.services.folder.uuid.uuid4", lambda: fixed)
    assert services.folder_choices().proposed_name == "desktop-7f3a9c12"

    with pytest.raises(services.NameTaken) as refused:
        services.turn_on(folder=google, name="desktop", now=NOW)
    assert refused.value.public_message == (
        "Tên “desktop” đã có trong thư mục đồng bộ. Đặt tên khác, ví dụ laptop-7f3a9c."
    )
    assert not Machine.objects.exists()

    monkeypatch.setattr("apps.sync.services.setup.uuid.uuid4", lambda: fixed)
    machine = services.turn_on(folder=google, name="", now=NOW)
    assert machine.name == "desktop-7f3a9c12"

    with pytest.raises(services.NameTaken):
        services.rename_machine("desktop")
    with pytest.raises(services.NameTaken):
        services.rename_machine("desktop-7f3a9c")
    assert Machine.objects.get().name == "desktop-7f3a9c12"

    # Renaming with an empty field proposes another name that avoids the used one.
    Machine.objects.filter(pk=machine.pk).update(name="other", machine_id=fixed)
    assert services.rename_machine("").name == "desktop-7f3a9c12"


def test_a_folder_without_pv_backup_checks_pv_sync_normally(keys: FakeKeys, google: Path) -> None:
    _write_key(google)
    _place_artifact(google, "desktop", kind="bundle")
    assert not (google / adapters.BACKUP_FOLDER_NAME).exists()

    with pytest.raises(services.NameTaken):
        services.turn_on(folder=google, name="desktop", now=NOW)
    assert services.turn_on(folder=google, name="laptop", now=NOW).name == "laptop"


def test_an_unreadable_pv_backup_is_the_folder_error(
    keys: FakeKeys, google: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _write_key(google)
    backup_dir = google / adapters.BACKUP_FOLDER_NAME
    backup_dir.mkdir(parents=True)

    with monkeypatch.context() as patch:
        make_unreadable(patch, backup_dir)
        assert services.folder_choices().folders[0].text == (
            "Chưa đọc được thư mục này. Đợi Google Drive tải xong rồi bấm “Tìm lại”."
        )
        with pytest.raises(services.FolderUnreadable):
            services.turn_on(folder=google, name="desktop", now=NOW)
        assert not Machine.objects.exists()

    services.turn_on(folder=google, name="desktop", now=NOW)
    with monkeypatch.context() as patch:
        make_unreadable(patch, backup_dir)
        with pytest.raises(services.SyncFolderFailed):
            services.rename_machine("laptop")
        with pytest.raises(services.SyncFolderFailed):
            services.sync_now(now=NOW)


@pytest.mark.parametrize("kind", ["bundle", "backup"])
def test_present_name_of_an_unsettled_machine_stays_allowed(
    keys: FakeKeys, google: Path, kind: str
) -> None:
    services.turn_on(folder=google, name="desktop", now=NOW)
    secret = keys.get() or ""
    _place_artifact(google, "desktop", kind=kind, secret=secret)

    # Only an identity file settles a machine; a bundle or backup under its name does not.
    assert services.can_rename()
    assert services.rename_machine("desktop").name == "desktop"


@pytest.mark.parametrize("kind", ["bundle", "backup"])
def test_files_arriving_before_first_sync_are_refused_without_claiming_or_receiving(
    keys: FakeKeys, google: Path, kind: str
) -> None:
    services.turn_on(folder=google, name="desktop", now=NOW)
    secret = keys.get() or ""
    _place_artifact(google, "desktop", kind=kind, secret=secret)
    # A peer bundle is also present: refusing before claiming must not receive it.
    _place_artifact(google, "laptop", kind="identity", secret=secret)
    _place_artifact(google, "laptop", kind="bundle", secret=secret)
    make_fiction("Truyện chưa gửi CANARY-PRIVATE")

    before = files_under(google)
    with pytest.raises(services.SameMachineName):
        services.sync_now(now=NOW)

    assert files_under(google) == before
    assert not (google / adapters.FOLDER_NAME / bundle.machine_file_name("desktop")).exists()
    assert not ReceivedBundle.objects.exists()
    assert SyncProblem.objects.get(machine="desktop").kind == ProblemKind.SAME_NAME
    assert services.can_rename()


@pytest.mark.parametrize("kind", ["bundle", "backup"])
def test_files_arriving_before_first_backup_are_refused_without_claiming_or_pruning(
    keys: FakeKeys, google: Path, kind: str
) -> None:
    services.turn_on(folder=google, name="desktop", now=NOW)
    secret = keys.get() or ""
    if kind == "bundle":
        _place_artifact(google, "desktop", kind="bundle", secret=secret)
    # Put 20 backups of the same name so pruning would remove old ones if it ran.
    backup_dir = google / adapters.BACKUP_FOLDER_NAME
    backup_dir.mkdir(parents=True, exist_ok=True)
    for offset in range(20):
        name = backups.backup_name("desktop", NOW - timedelta(days=offset * 35))
        (backup_dir / name).write_bytes(b"existing-desktop-backup")
    if kind == "bundle":
        # With bundle-only check, clear backups so the bundle alone triggers the refusal.
        for path in backup_dir.iterdir():
            path.unlink()
        (backup_dir / backups.backup_name("other", NOW)).write_bytes(b"other-backup")

    before = files_under(google)
    with pytest.raises(services.BackupError) as refused:
        services.backup_now(now=NOW)

    assert str(refused.value) == services.SameMachineName.public_message
    assert files_under(google) == before
    assert not (google / adapters.FOLDER_NAME / bundle.machine_file_name("desktop")).exists()
    assert Machine.objects.get().last_backup_at is None


@pytest.mark.parametrize("used_how", ["sequence", "received", "backup"])
def test_a_machine_that_used_the_folder_gets_its_identity_file_back(
    keys: FakeKeys, google: Path, used_how: str
) -> None:
    machine = services.turn_on(folder=google, name="desktop", now=NOW)
    secret = keys.get() or ""
    identity = google / adapters.FOLDER_NAME / bundle.machine_file_name("desktop")

    if used_how == "sequence":
        make_fiction("Truyện một")
        assert services.sync_now(now=NOW).sent == 1
        identity.unlink()
        services.sync_now(now=NOW)
    elif used_how == "received":
        _place_artifact(google, "desktop", kind="bundle", secret=secret)
        ReceivedBundle.objects.create(
            machine=machine.name, sequence=1, received_at=NOW, applied_at=NOW
        )
        services.sync_now(now=NOW)
    else:
        services.backup_now(now=NOW)
        identity.unlink()
        services.backup_now(now=NOW + timedelta(seconds=5))

    assert identity.exists()
    assert bundle.read_machine_file(identity.read_bytes(), secret=secret) == (
        "desktop",
        machine.machine_id,
    )


@pytest.mark.django_db(transaction=True)
def test_machine_restored_from_first_backup_gets_its_identity_file_back(
    keys: FakeKeys, google: Path, settings: Settings
) -> None:
    """The very first backup is sealed before `last_backup_at` is stored, so restoring it leaves
    `sequence` 0 and `last_backup_at` empty, with `fresh_from` > 0."""
    machine = services.turn_on(folder=google, name="desktop", now=NOW)
    secret = keys.get() or ""
    first_backup = services.backup_now(now=NOW)
    live = Path(settings.DATA_DIR) / "vault.sqlite3"
    save_test_db(live)

    assert services.restore_backup(first_backup, now=NOW + timedelta(minutes=1)) is True
    TwoMachines._load(live)
    restored = Machine.objects.get()
    assert restored.sequence == 0
    assert restored.last_backup_at is None
    assert restored.fresh_from > 0

    identity = google / adapters.FOLDER_NAME / bundle.machine_file_name("desktop")
    identity.unlink()
    services.sync_now(now=NOW + timedelta(minutes=2))
    assert identity.exists()
    assert bundle.read_machine_file(identity.read_bytes(), secret=secret) == (
        "desktop",
        machine.machine_id,
    )
