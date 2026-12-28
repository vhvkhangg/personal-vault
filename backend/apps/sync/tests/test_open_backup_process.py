"""Opening a real sealed backup with the real child process (docs/modules/sync.md → Looking into a
backup (S9a)). Temporary folders only; the child itself has none."""

from __future__ import annotations

import _winapi
import json
import sqlite3
from collections.abc import Callable, Iterator
from contextlib import closing, contextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from uuid import UUID

import pytest
from django.core.management import call_command
from django.db import DEFAULT_DB_ALIAS, connections
from django.db.backends.sqlite3.base import DatabaseWrapper
from pytest_django.fixtures import Settings

from apps.media.models import Media
from apps.sync import adapters, records, services
from apps.sync.services.open_backup import LastOpened
from apps.sync.tests.damage import MACHINE_TABLE, execute, overwrite_pages
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, PRIVATE, SECRET, change_backup, populate
from apps.sync.tests.test_open_backup import MODULE, STAMP
from apps.vault.models import Currency, Entry, TagGroup, WorkArc
from shared.ids import SEED_REV
from shared.plain_json import encode

type Records = dict[tuple[str, UUID], dict[str, Any]]

pytestmark = [
    # Not `transaction=True`: such a test leaves the database without the seeded rows.
    pytest.mark.django_db,
    pytest.mark.usefixtures("without_test_app"),
]


@pytest.fixture(autouse=True)
def _nothing_open(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(MODULE, "last_opened", LastOpened())


@pytest.fixture
def backup(keys: FakeKeys, drive: Path, settings: Settings) -> Path:
    """The sealed backup of a machine with a row of every synced table, beside its database."""
    keys.set(SECRET)
    services.set_machine_name("desktop")
    populate()
    name = services.backup_now(now=NOW)
    adapters.database_copy.copy_to(Path(settings.DATA_DIR) / "vault.sqlite3")
    return drive.parent / "PV-Backup" / name


def _here() -> Records:
    """Every record of the test database in the form a backup gives."""
    return {
        (entity, entity_id): json.loads(json.dumps(record, default=encode))
        for entity, entity_id, record in records.every_record()
    }


def _open() -> Records:
    return services.open_backup(STAMP, mode=PRIVATE, now=NOW).records


def _files(folder: Path) -> dict[str, bytes]:
    return {
        path.relative_to(folder).as_posix(): path.read_bytes()
        for path in folder.rglob("*")
        if path.is_file()
    }


def test_a_backup_gives_the_records_as_they_are_here_and_touches_no_file(
    backup: Path, tmp_path: Path, settings: Settings
) -> None:
    before = _files(tmp_path)
    assert "staging/vault.sqlite3" in before

    opened = _open()

    assert opened == _here()
    assert _files(tmp_path) == before  # the live database, its folder and the Drive folder
    text = json.dumps(list(opened.values()), ensure_ascii=False)
    for value in ("Địa điểm CANARY-PRIVATE", "45000", "10.772300", "2026-12-01T09:00:00+00:00"):
        assert value in text


def test_an_older_backup_is_brought_up_to_date_first(backup: Path) -> None:
    def one_migration_back(copy: Path) -> None:
        with adapters.restore_connection(copy):
            call_command("migrate", "sync", "0019", verbosity=0)
        with closing(sqlite3.connect(copy)) as db:
            query = "SELECT count(*) FROM django_migrations WHERE name = '0020_drop_early_hides'"
            assert db.execute(query).fetchone() == (0,)

    change_backup(backup, one_migration_back)
    assert _open() == _here()


def test_a_record_that_a_migration_adds_was_not_in_the_backup(backup: Path) -> None:
    """`vault` 0019 makes the group "Chủ đề" under a fixed id, `vault` 0025 adds the table of
    stages (`vault.workarc`) so rewinding to `vault` 0018 drops the sample's stages too, and
    `finance` 0002 adds the starting categories in a table that is itself new. A seeded row that
    was there stays."""

    def before_the_group(copy: Path) -> None:
        with adapters.restore_connection(copy):
            Media.objects.all().delete()  # `media` 0004 cannot be undone while there are pictures
            call_command("migrate", "vault", "0018", verbosity=0)
            call_command("migrate", "finance", "zero", verbosity=0)
            assert not TagGroup.objects.filter(name="Chủ đề").exists()

    change_backup(backup, before_the_group)
    here = _here()
    group = TagGroup.objects.get(name="Chủ đề")
    stages = list(WorkArc.objects.values_list("pk", flat=True))
    assert stages
    dong = "vault.currency", Currency.objects.get(code="VND").pk
    assert here[dong]["row"]["rev"] == str(SEED_REV)  # never edited

    opened = _open()

    lost = here.keys() - opened.keys()
    expected_lost_vault = {("vault.taggroup", group.pk)} | {
        ("vault.workarc", stage_id) for stage_id in stages
    }
    assert {key for key in lost if key[0].startswith("vault.")} == expected_lost_vault
    assert opened[dong] == here[dong]
    assert not any(entity == "finance.category" for entity, _ in opened)


@contextmanager
def _in_use(path: Path) -> Iterator[None]:
    """The database at `path` as the app has it open: with the same options, WAL among them."""
    original = connections[DEFAULT_DB_ALIAS]
    live = DatabaseWrapper({**original.settings_dict, "NAME": str(path)}, alias=DEFAULT_DB_ALIAS)
    connections[DEFAULT_DB_ALIAS] = live
    try:
        yield
    finally:
        connections[DEFAULT_DB_ALIAS] = original
        live.close()


def test_a_copy_as_the_app_makes_it_of_a_database_in_wal_mode(
    backup: Path, settings: Settings
) -> None:
    """SQLite does not load a file into memory whose header says WAL. `VACUUM INTO` writes one that
    does not, with what is still only in the `-wal`."""
    live = Path(settings.DATA_DIR) / "vault.sqlite3"

    def vacuum_into(copy: Path) -> None:
        copy.unlink()
        adapters.SqliteCopy().copy_to(copy)

    before = _here()
    with _in_use(live):
        assert Entry.objects.update(rating=9)
        assert live.read_bytes()[18:20] == b"\x02\x02"  # WAL
        assert live.with_name("vault.sqlite3-wal").stat().st_size > 0
        change_backup(backup, vacuum_into)
        here = _here()
    assert here != before

    assert _open() == here


def _damaged(copy: Path) -> None:
    overwrite_pages(copy, MACHINE_TABLE)


def _not_a_database(copy: Path) -> None:
    copy.write_bytes(b"not a database " * 500)


def _newer_known_app(copy: Path) -> None:
    _apply(copy, "sync", "9999_future")


def _newer_unknown_app(copy: Path) -> None:
    _apply(copy, "an_app_of_tomorrow", "0001_initial")


def _apply(copy: Path, app: str, name: str) -> None:
    execute(
        copy,
        "INSERT INTO django_migrations(app, name, applied) VALUES (?, ?, ?)",
        app,
        name,
        NOW.isoformat(),
    )


def _another_machine(copy: Path) -> None:
    execute(copy, "UPDATE sync_machine SET name = 'laptop'")


def _no_machine(copy: Path) -> None:
    execute(copy, "DELETE FROM sync_machine")


@pytest.mark.parametrize(
    ("change", "refusal"),
    [
        (_damaged, services.BackupDamaged),
        (_not_a_database, services.BackupDamaged),
        (_newer_known_app, services.BackupFromNewerApp),
        (_newer_unknown_app, services.BackupFromNewerApp),
        (_another_machine, services.NotOwnBackup),
        (_no_machine, services.BackupUnread),
    ],
)
def test_a_backup_that_cannot_be_used(
    backup: Path, change: Callable[[Path], None], refusal: type[services.BackupError]
) -> None:
    change_backup(backup, change)
    with pytest.raises(refusal):
        _open()


# --- the process -------------------------------------------------------------------------------


def _reader(tmp_path: Path, script: str, *, seconds: float = 60) -> adapters.ChildProcessReader:
    program = tmp_path / "child.py"
    program.write_text(script, encoding="utf-8")
    return adapters.ChildProcessReader(program=program, time_limit=timedelta(seconds=seconds))


def test_the_child_gets_none_of_the_apps_environment(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in ("PV_SECRET_KEY", "PV_DATA_DIR", "IDEAVERSE_PATH", "PYTHONPATH"):
        monkeypatch.setenv(name, "CANARY-PRIVATE")
    answer = _reader(tmp_path, "import json, os; print(json.dumps(dict(os.environ)))").read(b"")
    given = json.loads(answer)
    assert "CANARY-PRIVATE" not in given.values()
    assert given["DJANGO_SETTINGS_MODULE"] == "config.settings.backup_copy"
    assert given["PYTHON_KEYRING_BACKEND"] == "keyring.backends.null.Keyring"
    assert not {"LOCALAPPDATA", "USERPROFILE", "APPDATA", "PATH"} & given.keys()


def test_the_child_gets_the_bytes_and_its_answer_comes_back_as_it_is(tmp_path: Path) -> None:
    echo = "import sys; sys.stdout.buffer.write(sys.stdin.buffer.read())"
    data = bytes(range(256)) * 10_000  # more than a pipe holds
    assert _reader(tmp_path, echo).read(data) == data


def test_a_child_that_fails_says_nothing_of_why(tmp_path: Path) -> None:
    failing = "import sys; print('CANARY-PRIVATE'); sys.exit('CANARY-PRIVATE')"
    with pytest.raises(adapters.BackupNotRead) as failed:
        _reader(tmp_path, failing).read(b"")
    assert "CANARY-PRIVATE" not in repr(failed.value)
    assert failed.value.__context__ is None or failed.value.__suppress_context__


@pytest.mark.parametrize("size", [0, 5_000_000], ids=["no input", "input it never reads"])
def test_a_child_that_never_ends_is_stopped_at_the_limit_and_leaves_no_process(
    tmp_path: Path, size: int
) -> None:
    pid_file = tmp_path / "pid"
    endless = (
        "import os, pathlib, time\n"
        f"pathlib.Path({str(pid_file)!r}).write_text(str(os.getpid()))\n"
        "time.sleep(600)\n"
    )
    with pytest.raises(adapters.BackupNotRead):
        _reader(tmp_path, endless, seconds=5).read(b"x" * size)
    assert _has_ended(int(pid_file.read_text()))


def _has_ended(pid: int) -> bool:
    """The Python that ran the script, not only the launcher of the virtual environment."""
    synchronize = 0x00100000
    try:
        process = _winapi.OpenProcess(synchronize, False, pid)
    except OSError:
        return True  # nothing has this number any more
    try:
        return _winapi.WaitForSingleObject(process, 10_000) == _winapi.WAIT_OBJECT_0
    finally:
        _winapi.CloseHandle(process)
