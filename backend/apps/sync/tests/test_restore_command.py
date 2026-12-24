from __future__ import annotations

import ast
import gzip
import sqlite3
from contextlib import closing
from datetime import datetime
from io import StringIO
from pathlib import Path

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from django.db import connection
from pytest_django.fixtures import Settings

from apps.fiction.selectors import list_fiction
from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, bundle, services
from apps.sync.models import GiveUp, ReceivedBundle
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET
from apps.vault import services as vault
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db(transaction=True)


@pytest.fixture
def live_db(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> Path:
    data_dir = tmp_path / "data"
    data_dir.mkdir()
    (data_dir / "app.lock").touch()  # as wherever the app ran once
    settings.DATA_DIR = data_dir
    keys.set(SECRET)
    services.set_machine_name("desktop")
    return data_dir / "vault.sqlite3"


def _files(root: Path) -> dict[Path, bytes]:
    return {p.relative_to(root): p.read_bytes() for p in root.rglob("*") if p.is_file()}


@pytest.mark.parametrize("code", ["missing", "unreadable"])
def test_restore_refuses_missing_or_unreadable_own_tail(
    code: str, live_db: Path, drive: Path, tmp_path: Path
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("New CANARY-PRIVATE story")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    emitted = drive / "desktop-000001.age"
    if code == "missing":
        emitted.unlink()
    else:
        emitted.write_bytes(b"corrupted bundle")
    before = _files(tmp_path)

    with pytest.raises(CommandError, match=r"máy này: 000001\.") as exc:
        call_command("restore_backup", name, "--yes", stdout=StringIO())
    assert (
        "Google Drive đang tải hoặc thiếu file PV-Chia-khoa thì đợi rồi thử lại trước khi bỏ hẳn."
        in str(exc.value)
    )

    assert _files(tmp_path) == before


def test_second_restore_refuses_a_missing_bundle_replayed_by_the_first(
    live_db: Path, drive: Path, tmp_path: Path
) -> None:
    make_fiction("Before the backup CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    late = make_fiction("After the backup CANARY-PRIVATE")
    assert services.sync_now(now=NOW).sent == 2
    adapters.database_copy.copy_to(live_db)

    assert services.restore_backup(name, now=NOW)
    with closing(sqlite3.connect(live_db)) as installed:
        assert installed.execute("SELECT sequence FROM sync_machine").fetchone() == (1,)
        assert installed.execute(
            "SELECT id FROM vault_entry WHERE id = ?", [late.pk.hex]
        ).fetchone() == (late.pk.hex,)
    (drive / "desktop-000002.age").unlink()
    before = _files(tmp_path)

    with pytest.raises(CommandError, match=r"máy này: 000002\."):
        call_command("restore_backup", name, "--yes", stdout=StringIO())

    assert _files(tmp_path) == before


def test_restore_refuses_if_drive_loses_an_own_bundle_during_catchup(
    live_db: Path, drive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("New CANARY-PRIVATE story")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    previous = live_db.read_bytes()
    before = _files(tmp_path)

    class InterruptedDrive(adapters.SyncFolder):
        checked = False

        def read(self, name: str) -> bytes:
            if name == "desktop-000001.age":
                if self.checked:
                    assert live_db.read_bytes() == previous
                    raise FileNotFoundError(name)
                self.checked = True
            return super().read(name)

    folder = InterruptedDrive(drive)
    monkeypatch.setattr(adapters, "sync_folder", lambda: folder)

    with pytest.raises(CommandError, match=r"máy này: 000001\."):
        call_command("restore_backup", name, "--yes", stdout=StringIO())

    assert _files(tmp_path) == before


def test_restore_has_no_option_to_skip_missing_bundles(
    live_db: Path, drive: Path, tmp_path: Path
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("New CANARY-PRIVATE story")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    (drive / "desktop-000001.age").unlink()
    before = _files(tmp_path)

    with pytest.raises(CommandError, match=r"unrecognized arguments: --anyway"):
        call_command("restore_backup", name, "--yes", "--anyway", stdout=StringIO())

    assert _files(tmp_path) == before


def test_give_up_names_a_missing_tail_above_the_highest_file(live_db: Path, drive: Path) -> None:
    for number in range(1, 6):
        make_fiction(f"CANARY-PRIVATE prefix {number}")
        assert services.sync_now(now=NOW).sent == number
    unsent = make_fiction("CANARY-PRIVATE unsent at backup")
    name = services.backup_now(now=NOW)
    make_fiction("CANARY-PRIVATE lost tail")
    assert services.sync_now(now=NOW).sent == 6
    adapters.database_copy.copy_to(live_db)
    (drive / "desktop-000006.age").unlink()

    output = StringIO()
    call_command("restore_backup", name, "--give-up", "--yes", stdout=output)

    assert "Bỏ hẳn gói 000006 của máy này" in output.getvalue()
    with adapters.restore_connection(live_db):
        receipt = ReceivedBundle.objects.get(machine="desktop", sequence=6)
        assert receipt.applied_at == receipt.given_up_at == receipt.received_at
        assert GiveUp.objects.get(machine="desktop").from_sequence == 6
        pushed = services.sync_now(now=NOW).sent
        assert pushed is not None
        assert pushed > 6
    sent = bundle.read_bundle(
        (drive / bundle.bundle_file_name("desktop", pushed)).read_bytes(), secret=SECRET
    )
    assert sent.gives_up == 6
    assert [change["id"] for change in sent.changes] == [str(unsent.pk)]


def test_give_up_with_no_lost_bundle_restores_normally(live_db: Path) -> None:
    name = services.backup_now(now=NOW)
    later = make_fiction("CANARY-PRIVATE later record")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)

    output = StringIO()
    call_command("restore_backup", name, "--give-up", "--yes", stdout=output)

    assert "Đã khôi phục" in output.getvalue()
    assert "Bỏ hẳn" not in output.getvalue()
    with adapters.restore_connection(live_db):
        assert list_fiction(mode=PRIVATE).filter(pk=later.pk).exists()
        assert not GiveUp.objects.exists()


def test_give_up_warns_before_confirmation_and_declining_leaves_files_unchanged(
    live_db: Path, drive: Path, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("CANARY-PRIVATE lost tail")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    (drive / "desktop-000001.age").unlink()
    before = _files(tmp_path)
    output = StringIO()

    def decline() -> str:
        assert "Bỏ hẳn gói 000001 của máy này" in output.getvalue()
        assert "Gõ yes" in output.getvalue()
        return "no"

    monkeypatch.setattr("builtins.input", decline)
    call_command("restore_backup", name, "--give-up", stdout=output)

    assert "Đã hủy" in output.getvalue()
    assert _files(tmp_path) == before


@pytest.mark.parametrize(
    ("given_up", "dropped"),
    [
        (range(5, 6), "Bỏ hẳn gói 000005 của máy này."),
        (range(5, 9), "Bỏ hẳn các gói từ 000005 trở đi của máy này, kể cả gói vẫn đọc được."),
    ],
)
def test_the_note_about_own_bundles_says_which_ones_are_dropped(
    given_up: range, dropped: str
) -> None:
    name = "desktop-20261201-160000.bak.age"
    choice = services.RestoreChoice(
        backup=services.BackupFile(name, "desktop", datetime(2026, 12, 1, 16, 0), 1),
        given_up=given_up,
        takes_over=False,
        sets_aside=False,
        is_machine_known=True,
        is_waiting_lost=False,
        left_behind=services.LeftBehind.NONE,
    )
    assert services.restore_notes(choice) == [
        f"{dropped} Những gì máy kia chưa nhận từ các gói này sẽ mất; những gì nó đã nhận sẽ "
        "được gửi lại ở lần đồng bộ tới."
    ]


@pytest.mark.parametrize(
    ("left_behind", "note"),
    [
        (
            services.LeftBehind.SOME,
            "Trên máy này có thay đổi chưa đồng bộ và không có trong bản sao lưu này; sau khi "
            "khôi phục, chúng chỉ còn trong file before-restore. Muốn giữ thì mở app và đồng bộ "
            "trước.",
        ),
        (
            services.LeftBehind.UNKNOWN,
            "Không đọc được hết dữ liệu cũ nên không biết có thay đổi nào chưa đồng bộ hay không; "
            "nếu có, chúng chỉ còn trong file before-restore.",
        ),
    ],
)
def test_the_note_about_changes_left_behind_follows_the_one_about_the_data_set_aside(
    left_behind: services.LeftBehind, note: str
) -> None:
    name = "desktop-20261201-160000.bak.age"
    choice = services.RestoreChoice(
        backup=services.BackupFile(name, "desktop", datetime(2026, 12, 1, 16, 0), 1),
        given_up=range(0),
        takes_over=False,
        sets_aside=True,
        is_machine_known=False,
        is_waiting_lost=False,
        left_behind=left_behind,
    )
    notes = services.restore_notes(choice)
    assert notes[:2] == [
        "Dữ liệu đang có trên máy này được cất sang file before-restore, không bị xóa.",
        note,
    ]
    assert len(notes) == 3


def test_the_command_says_before_yes_that_changes_are_left_behind(
    live_db: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("CANARY-PRIVATE not sent")
    adapters.database_copy.copy_to(live_db)
    output = StringIO()

    def decline() -> str:
        assert "Trên máy này có thay đổi chưa đồng bộ" in output.getvalue()
        return "no"

    monkeypatch.setattr("builtins.input", decline)
    call_command("restore_backup", name, stdout=output)

    assert "Đã hủy" in output.getvalue()
    assert "CANARY-PRIVATE" not in output.getvalue()


def test_missing_own_bundles_come_with_their_numbers(live_db: Path, drive: Path) -> None:
    name = services.backup_now(now=NOW)
    make_fiction("CANARY-PRIVATE lost tail")
    assert services.sync_now(now=NOW).sent == 1
    adapters.database_copy.copy_to(live_db)
    (drive / "desktop-000001.age").unlink()
    with pytest.raises(services.MissingOwnBundles) as refusal:
        services.restore_backup(name, now=NOW)
    assert refusal.value.numbers == ("000001",)
    assert str(refusal.value) == (
        "Thiếu hoặc không đọc được gói đồng bộ của máy này: 000001. Google Drive đang tải hoặc "
        "thiếu file PV-Chia-khoa thì đợi rồi thử lại trước khi bỏ hẳn."
    )


def test_no_text_of_the_services_names_an_option() -> None:
    """They are shown on a page too; only the command knows its options."""
    folder = Path(services.__file__).parent
    texts = [
        (path.name, node.value)
        for path in folder.glob("*.py")
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8")))
        if isinstance(node, ast.Constant) and isinstance(node.value, str)
    ]
    assert len(texts) > 100
    assert [found for found in texts if "--" in found[1]] == []


def test_list_refuses_give_up(live_db: Path) -> None:
    with pytest.raises(CommandError, match="Dùng --list hoặc nhập tên file sao lưu"):
        call_command("restore_backup", "--list", "--give-up", stdout=StringIO())


def _rewind_backup_migration(backup: Path, copy: Path) -> None:
    copy.write_bytes(gzip.decompress(adapters.unseal(backup.read_bytes(), SECRET)))
    with adapters.restore_connection(copy):
        call_command("migrate", "sync", "0005_resolve_conflicts", verbosity=0)
        call_command("migrate", "vault", "0015_first_changes", verbosity=0)
    backup.write_bytes(adapters.seal(gzip.compress(copy.read_bytes()), SECRET))


@pytest.mark.parametrize("older_schema", [False, True])
def test_restore_keeps_a_later_hide_out_of_public_view_before_start(
    older_schema: bool, live_db: Path, drive: Path, tmp_path: Path
) -> None:
    story = make_fiction("Public at backup CANARY-PRIVATE")
    assert list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert services.sync_now(now=NOW).sent == 1
    name = services.backup_now(now=NOW)
    if older_schema:
        _rewind_backup_migration(drive.parent / "PV-Backup" / name, tmp_path / "prior.sqlite3")
    vault.set_nsfw(story.pk, mode=PRIVATE, nsfw=True, now=NOW)
    assert services.sync_now(now=NOW).sent == 2
    adapters.database_copy.copy_to(live_db)
    shared = _files(drive.parent)

    call_command("restore_backup", name, "--yes", stdout=StringIO())

    with closing(sqlite3.connect(live_db)) as installed:
        assert installed.execute(
            "SELECT nsfw FROM vault_entry WHERE id = ?", [story.pk.hex]
        ).fetchone() == (1,)
        installed.backup(connection.connection)
    assert list_fiction(mode=PrivacyMode.PRIVATE).filter(pk=story.pk).exists()
    assert not list_fiction(mode=PrivacyMode.PUBLIC).filter(pk=story.pk).exists()
    assert _files(drive.parent) == shared
