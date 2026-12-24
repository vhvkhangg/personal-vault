"""A restore stopped at any moment while it swaps the files (docs/modules/sync.md → Restore from
the app (S8), A restore cut off)."""

from __future__ import annotations

import os
import sqlite3
from collections.abc import Callable
from contextlib import ExitStack, closing
from datetime import timedelta
from io import StringIO
from pathlib import Path
from typing import Any

import pytest
from django.core.management import call_command
from django.core.management.base import CommandError
from pytest_django.fixtures import Settings

from apps.fiction.tests.factories import make_fiction
from apps.sync import adapters, services
from apps.sync.tests.damage import (
    held_by_another_program,
    held_without_sharing,
    save_test_db,
)
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import NOW, SECRET

pytestmark = pytest.mark.django_db(transaction=True)

STAMP = "20261201-160000"
PUT_BACK = "Lần khôi phục trước bị dừng giữa chừng; dữ liệu cũ đã được đặt lại."
# What a swap does to the files: the marker written (2: its rename, and the temporary name
# removed), four files moved aside, the copy moved in, the marker removed.
STEPS = 8
ALL_ASIDE = 6
COPY_IS_IN = 7  # from this step on the restored database is in place
SUFFIXES = ("", "-journal", "-wal", "-shm")


class PowerCut(BaseException):
    """Not an `OSError`: nothing is rolled back, as when the process is gone."""


class Steps:
    """Counts what is done to files, and stops everything after `last` of them."""

    def __init__(self, monkeypatch: pytest.MonkeyPatch, *, last: int | None = None) -> None:
        self.done = 0
        self._last = last
        for name in ("rename", "unlink"):
            monkeypatch.setattr(Path, name, self._counting(getattr(Path, name)))

    def _counting(self, real: Callable[..., Any]) -> Callable[..., Any]:
        def call(path: Path, *args: Any, **kwargs: Any) -> Any:
            if self.done == self._last:
                raise PowerCut
            result = real(path, *args, **kwargs)
            self.done += 1
            if self.done == self._last:
                raise PowerCut
            return result

        return call


@pytest.fixture
def data(tmp_path: Path, settings: Settings) -> Path:
    """A data dir whose database was not closed: one row is only in the `-wal`, and a finished
    `-journal` was left too. An earlier restore set its files aside."""
    folder = tmp_path / "data"
    folder.mkdir()
    settings.DATA_DIR = folder
    source = tmp_path / "source.sqlite3"
    with closing(sqlite3.connect(source)) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE story (name TEXT)")
        db.execute("INSERT INTO story VALUES ('in the file')")
        db.commit()
        db.execute("PRAGMA wal_checkpoint(TRUNCATE)")
        db.execute("INSERT INTO story VALUES ('only in the wal')")
        db.commit()
        for suffix in ("", "-wal", "-shm"):
            content = source.with_name(source.name + suffix).read_bytes()
            (folder / f"vault.sqlite3{suffix}").write_bytes(content)
    (folder / "vault.sqlite3-journal").write_bytes(b"\0" * 512)
    for suffix in ("", "-wal"):
        earlier = folder / f"vault.sqlite3.before-restore-20200101-000000{suffix}"
        earlier.write_bytes(b"set aside earlier")
    return folder


@pytest.fixture
def copy(tmp_path: Path) -> Path:
    path = tmp_path / "copy.sqlite3"
    with closing(sqlite3.connect(path)) as db, db:
        db.execute("CREATE TABLE story (name TEXT)")
        db.execute("INSERT INTO story VALUES ('restored')")
    return path


def _files(folder: Path) -> dict[str, bytes]:
    return {path.name: path.read_bytes() for path in folder.iterdir()}


def _stories(folder: Path) -> list[str]:
    with closing(sqlite3.connect(folder / "vault.sqlite3")) as db:
        return [name for (name,) in db.execute("SELECT name FROM story ORDER BY rowid")]


def _cut(step: int, action: Callable[[], object]) -> None:
    with pytest.MonkeyPatch.context() as patch:
        Steps(patch, last=step)
        with pytest.raises(PowerCut):
            action()


def _swap(copy: Path) -> None:
    adapters.install_restore(copy, stamp=STAMP)


def test_the_steps_below_are_all_of_them(data: Path, copy: Path) -> None:
    with pytest.MonkeyPatch.context() as patch:
        steps = Steps(patch)
        _swap(copy)
    assert steps.done == STEPS
    assert _stories(data) == ["restored"]
    assert not (data / adapters.RESTORE_MARKER_FILENAME).exists()


@pytest.mark.parametrize("step", range(STEPS + 1))
def test_a_swap_cut_off_leaves_the_old_database_whole_or_the_restored_one(
    data: Path, copy: Path, step: int
) -> None:
    before = _files(data)
    _cut(step, lambda: _swap(copy))
    is_moved = 3 <= step < COPY_IS_IN

    assert adapters.finish_cut_off_restore() is is_moved

    after = {name: raw for name, raw in _files(data).items() if not name.endswith(".tmp")}
    assert adapters.RESTORE_MARKER_FILENAME not in after
    assert adapters.finish_cut_off_restore() is False
    assert after.items() <= _files(data).items()  # the second time changed nothing
    if step < COPY_IS_IN:
        assert after == before
        assert _stories(data) == ["in the file", "only in the wal"]
    else:
        aside = {name: raw for name, raw in before.items() if "before-restore" in name} | {
            name.replace("vault.sqlite3", f"vault.sqlite3.before-restore-{STAMP}"): raw
            for name, raw in before.items()
            if "before-restore" not in name
        }
        del after["vault.sqlite3"]
        assert after == aside  # nothing of the old database lies beside the restored one
        assert _stories(data) == ["restored"]


@pytest.fixture
def interrupted(data: Path, tmp_path: Path) -> Path:
    """The data dir of a database cut off inside a write: its file already has pages of it, and
    only the `-journal` can take them back."""
    source = tmp_path / "interrupted.sqlite3"
    with closing(sqlite3.connect(source)) as db:
        db.execute("PRAGMA cache_size=1")
        db.execute("CREATE TABLE story (name TEXT)")
        db.execute("INSERT INTO story VALUES ('committed')")
        db.commit()
        committed = source.read_bytes()
        db.execute("UPDATE story SET name = 'half written'")
        db.executemany("INSERT INTO story VALUES (?)", [("half written " * 100,)] * 200)
        assert source.read_bytes() != committed
        for path in data.glob("vault.sqlite3*"):
            path.unlink()
        for suffix in ("", "-journal"):
            content = source.with_name(source.name + suffix).read_bytes()
            (data / f"vault.sqlite3{suffix}").write_bytes(content)
    return data


@pytest.mark.parametrize("step", range(7))
def test_an_interrupted_write_goes_with_its_database_and_never_into_the_other(
    interrupted: Path, copy: Path, step: int
) -> None:
    _cut(step, lambda: _swap(copy))
    adapters.finish_cut_off_restore()
    assert _stories(interrupted) == (["committed"] if step < 5 else ["restored"])


def test_a_database_that_another_program_made_meanwhile_is_left_alone(
    data: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _files(data)
    live = data / "vault.sqlite3"
    real = Path.rename

    def rename(self: Path, target: Path) -> Path:
        if self.name == "vault.sqlite3-shm":  # the last of the old files moves
            live.write_bytes(b"made by another program")
        return real(self, target)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "rename", rename)
        with pytest.raises(FileExistsError):
            _swap(copy)
    assert adapters.finish_cut_off_restore() is False

    after = _files(data)
    assert after.pop("vault.sqlite3") == b"made by another program"
    aside = f"vault.sqlite3.before-restore-{STAMP}"
    assert after == {
        name if "before-restore" in name else name.replace("vault.sqlite3", aside): raw
        for name, raw in before.items()
    }
    (data / aside).rename(live.with_name("old.sqlite3"))
    (data / f"{aside}-wal").rename(live.with_name("old.sqlite3-wal"))
    with closing(sqlite3.connect(data / "old.sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM story").fetchone() == (2,)


@pytest.mark.parametrize("step", range(6))
def test_putting_the_files_back_can_be_cut_off_too(data: Path, copy: Path, step: int) -> None:
    """The database goes back last: once it is there, nothing of it is still aside."""
    before = _files(data)
    _cut(ALL_ASIDE, lambda: _swap(copy))
    _cut(step, adapters.finish_cut_off_restore)

    adapters.finish_cut_off_restore()

    assert _files(data) == before


def test_a_cut_off_restore_on_a_new_computer_puts_nothing_back(data: Path, copy: Path) -> None:
    for suffix in SUFFIXES:
        (data / f"vault.sqlite3{suffix}").unlink()
    before = _files(data)
    _cut(2, lambda: _swap(copy))
    assert adapters.finish_cut_off_restore() is False
    assert _files(data) == before


def test_a_file_that_cannot_go_back_keeps_the_marker(
    data: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _files(data)
    _cut(ALL_ASIDE, lambda: _swap(copy))
    cut_off = _files(data)
    with monkeypatch.context() as patch:
        _refuse_rename(patch, f"vault.sqlite3.before-restore-{STAMP}-shm")
        with pytest.raises(PermissionError):
            adapters.finish_cut_off_restore()
    assert _files(data) == cut_off
    assert adapters.finish_cut_off_restore() is True
    assert _files(data) == before


def _refuse_rename(monkeypatch: pytest.MonkeyPatch, *names: str) -> None:
    real = Path.rename

    def rename(self: Path, target: Path) -> Path:
        if self.name in names:
            raise PermissionError("held")
        return real(self, target)

    monkeypatch.setattr(Path, "rename", rename)


def test_a_roll_back_that_cannot_finish_never_leaves_the_database_without_its_wal(
    data: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    before = _files(data)
    with monkeypatch.context() as patch:
        _refuse_rename(patch, copy.name, f"vault.sqlite3.before-restore-{STAMP}-wal")
        with pytest.raises(PermissionError):
            _swap(copy)
    assert not (data / "vault.sqlite3").exists()
    assert adapters.finish_cut_off_restore() is True
    assert _files(data) == before


def test_a_swap_that_ended_stands_when_the_marker_cannot_go(
    data: Path, copy: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    real = Path.unlink

    def unlink(self: Path, missing_ok: bool = False) -> None:
        if self.name == adapters.RESTORE_MARKER_FILENAME:
            raise PermissionError("held")
        real(self, missing_ok=missing_ok)

    with monkeypatch.context() as patch:
        patch.setattr(Path, "unlink", unlink)
        _swap(copy)
    assert _stories(data) == ["restored"]
    assert adapters.finish_cut_off_restore() is False
    assert not (data / adapters.RESTORE_MARKER_FILENAME).exists()
    assert _stories(data) == ["restored"]


def test_a_database_held_by_another_program_stops_the_swap_at_its_first_move(
    data: Path, copy: Path
) -> None:
    before = _files(data)
    with held_without_sharing(data / "vault.sqlite3"), pytest.raises(PermissionError):
        _swap(copy)
    assert _files(data) == before  # no marker either
    assert copy.exists()


@pytest.mark.parametrize("step", range(STEPS + 1))
def test_the_check_at_the_start_first_puts_a_cut_off_restore_right(
    data: Path, copy: Path, step: int
) -> None:
    """Otherwise it would find no database, and the app would make an empty one."""
    _cut(step, lambda: _swap(copy))
    with pytest.raises(SystemExit) as ended:
        call_command("start_check")
    assert ended.value.code == 0
    assert not (data / adapters.RESTORE_MARKER_FILENAME).exists()
    old = ["in the file", "only in the wal"]
    assert _stories(data) == (old if step < COPY_IS_IN else ["restored"])


def test_the_check_at_the_start_says_when_the_old_database_cannot_go_back(
    data: Path, copy: Path
) -> None:
    _cut(ALL_ASIDE, lambda: _swap(copy))
    cut_off = _files(data)
    errors = StringIO()
    with (
        held_without_sharing(data / f"vault.sqlite3.before-restore-{STAMP}"),
        pytest.raises(SystemExit) as ended,
    ):
        call_command("start_check", stderr=errors)
    assert ended.value.code == 1
    assert "Chương trình khác đang giữ file dữ liệu" in errors.getvalue()
    left = {name: raw for name, raw in _files(data).items() if name != "app.lock"}
    assert "vault.sqlite3" not in left
    assert sorted(left.values()) == sorted(cut_off.values())  # nothing is lost


# --- the services and the command ------------------------------------------------------------


@pytest.fixture
def machine(keys: FakeKeys, drive: Path, tmp_path: Path, settings: Settings) -> tuple[Path, str]:
    """The data dir of a machine with one backup, whose next restore was cut off."""
    folder = tmp_path / "desktop"
    folder.mkdir()
    settings.DATA_DIR = folder
    keys.set(SECRET)
    services.set_machine_name("desktop")
    make_fiction("Truyện CANARY-PRIVATE")
    name = services.backup_now(now=NOW)
    save_test_db(folder / "vault.sqlite3")
    copy = tmp_path / "half.sqlite3"
    copy.write_bytes(b"never moved in")
    _cut(3, lambda: _swap(copy))
    assert not (folder / "vault.sqlite3").exists()
    return folder, name


def _run(*arguments: str) -> list[str]:
    output = StringIO()
    call_command("restore_backup", *arguments, stdout=output)
    return output.getvalue().splitlines()


def test_the_list_first_puts_the_old_database_back_and_says_so_once(
    machine: tuple[Path, str],
) -> None:
    folder, name = machine
    first, listed = _run("--list")
    assert first == PUT_BACK
    assert listed.startswith(name)
    assert (folder / "vault.sqlite3").exists()
    assert _run("--list") == [listed]


def test_the_restore_first_puts_the_old_database_back_and_says_so(
    machine: tuple[Path, str],
) -> None:
    folder, name = machine
    old = (folder / f"vault.sqlite3.before-restore-{STAMP}").read_bytes()

    said = _run(name, "--yes")

    assert said[0] == PUT_BACK
    assert "Máy này sẽ trở thành" not in " ".join(said)  # it knows its old database again
    assert said[-1] == "Đã khôi phục. Hãy mở lại Personal Vault."
    [aside] = folder.glob("*.before-restore-*")
    assert aside.read_bytes() == old


@pytest.mark.parametrize("use", ["list", "restore"])
def test_the_services_put_it_back_without_the_command(machine: tuple[Path, str], use: str) -> None:
    folder, name = machine
    if use == "list":
        assert [backup.name for backup in services.list_backups()] == [name]
    else:
        seen: list[bool] = []

        def decline(choice: services.RestoreChoice) -> bool:
            seen.append(choice.is_machine_known)
            return False

        services.restore_backup(name, now=NOW, confirm=decline)
        assert seen == [True]
    assert (folder / "vault.sqlite3").exists()


def test_a_restore_that_swaps_files_elsewhere_is_left_alone(machine: tuple[Path, str]) -> None:
    folder, _ = machine
    before = _files(folder)
    with (
        held_by_another_program(folder),
        pytest.raises(CommandError, match="Personal Vault đang chạy"),
    ):
        _run("--list")
    assert _files(folder).items() >= before.items()


def test_a_restore_that_swaps_files_in_this_process_is_left_alone(
    machine: tuple[Path, str],
) -> None:
    folder, name = machine
    marker = folder / adapters.RESTORE_MARKER_FILENAME

    def look_at_the_list(choice: services.RestoreChoice) -> bool:
        marker.write_text(STAMP, encoding="utf-8")
        with pytest.raises(services.BackupError, match="Đang sao lưu hoặc khôi phục"):
            services.list_backups()
        assert marker.exists()
        marker.unlink()
        return False

    assert not services.restore_backup(name, now=NOW, confirm=look_at_the_list)


def test_a_file_held_by_another_program_is_said(
    machine: tuple[Path, str], monkeypatch: pytest.MonkeyPatch
) -> None:
    folder, _ = machine
    with monkeypatch.context() as patch:
        _refuse_rename(patch, f"vault.sqlite3.before-restore-{STAMP}")
        with pytest.raises(CommandError, match="Chương trình khác đang giữ file dữ liệu"):
            _run("--list")
    assert _run("--list")[0] == PUT_BACK
    assert (folder / "vault.sqlite3").exists()


@pytest.mark.parametrize("use", ["command", "service"])
def test_an_old_plain_copy_goes_even_when_the_files_cannot_be_put_back(
    machine: tuple[Path, str], monkeypatch: pytest.MonkeyPatch, use: str
) -> None:
    folder, name = machine
    left = folder / "pv-restore-1234abcd"
    left.mkdir()
    (left / "copy.sqlite3").write_bytes(b"plain copy")
    os.utime(left, (0, 0))
    _refuse_rename(monkeypatch, f"vault.sqlite3.before-restore-{STAMP}")
    restore: Callable[[], object] = {
        "command": lambda: _run(name, "--yes"),
        "service": lambda: services.restore_backup(name, now=NOW),
    }[use]
    with pytest.raises(
        (CommandError, services.BackupError), match="Chương trình khác đang giữ file dữ liệu"
    ):
        restore()
    assert not left.exists()
    assert (folder / adapters.RESTORE_MARKER_FILENAME).exists()


def test_a_restore_stands_when_its_temporary_folder_cannot_be_removed(
    machine: tuple[Path, str],
) -> None:
    """An antivirus may still read a file there after the new database is in place."""
    folder, name = machine
    with ExitStack() as held:

        def hold_a_file(choice: services.RestoreChoice) -> bool:
            [temporary] = folder.glob("pv-restore-*")
            (temporary / "scanned").write_bytes(b"")
            held.enter_context(held_without_sharing(temporary / "scanned"))
            return True

        assert services.restore_backup(name, now=NOW + timedelta(hours=1), confirm=hold_a_file)
    with closing(sqlite3.connect(folder / "vault.sqlite3")) as db:
        assert db.execute("SELECT count(*) FROM django_session").fetchone() == (0,)
    assert len(list(folder.glob("*.before-restore-*"))) == 1
    [left] = folder.glob("pv-restore-*")
    os.utime(left, (0, 0))
    adapters.clear_backup_staging(now=NOW)
    assert not left.exists()
