"""The data dir as a bad disk or another program leaves it."""

from __future__ import annotations

import _winapi
import msvcrt
import sqlite3
from collections.abc import Iterator
from contextlib import closing, contextmanager
from pathlib import Path

from django.db import connection

RECEIVED_TABLE = "type = 'table' AND name = 'sync_receivedbundle'"
RECEIVED_INDEXES = "type = 'index' AND tbl_name = 'sync_receivedbundle'"
OUTGOING_TABLE = "type = 'table' AND name = 'sync_outgoingbundle'"
OUTGOING_INDEXES = "type = 'index' AND tbl_name = 'sync_outgoingbundle'"
MACHINE_TABLE = "type = 'table' AND name = 'sync_machine'"


def save_test_db(path: Path) -> None:
    """The test database as a file of its own."""
    connection.ensure_connection()
    assert connection.connection is not None
    with closing(sqlite3.connect(path)) as out:
        connection.connection.backup(out)


def execute(path: Path, sql: str, *values: object) -> None:
    with closing(sqlite3.connect(path)) as db, db:
        db.execute(sql, values)


def _first_pages(path: Path, *conditions: str) -> tuple[int, list[int]]:
    """The page size, and where the first page of each matching table or index starts."""
    with closing(sqlite3.connect(path)) as db:
        size = db.execute("PRAGMA page_size").fetchone()[0]
        pages = [
            row[0]
            for condition in conditions
            for row in db.execute(
                f"SELECT rootpage FROM sqlite_master WHERE {condition}"  # noqa: S608 - constants
            )
        ]
    assert len(pages) >= len(conditions)
    return size, [(page - 1) * size for page in pages]


def overwrite_pages(path: Path, *conditions: str) -> None:
    """Fill the first page of each matching table or index with 0xFF, as a bad sector would."""
    size, starts = _first_pages(path, *conditions)
    with path.open("r+b") as file:
        for start in starts:
            file.seek(start)
            file.write(b"\xff" * size)


@contextmanager
def writes_lost(path: Path, *conditions: str) -> Iterator[None]:
    """What is written meanwhile never reaches these pages. Each stays well formed, so SQLite
    reads the table or the index without the new row and without an error."""
    size, starts = _first_pages(path, *conditions)
    before = path.read_bytes()
    yield
    with path.open("r+b") as file:
        for start in starts:
            file.seek(start)
            file.write(before[start : start + size])


def cut_off_while_writing(path: Path) -> None:
    """The computer went off inside a write: the file already holds pages of it, among them
    another machine, and only the `-journal` beside it can take them back."""
    aside = path.with_name("writing.sqlite3")
    path.rename(aside)
    with closing(sqlite3.connect(aside)) as db:
        assert db.execute("PRAGMA journal_mode=DELETE").fetchone() == ("delete",)
        db.execute("PRAGMA cache_size=1")  # pages go to the file before the write ends
        committed = aside.read_bytes()
        db.execute("UPDATE sync_machine SET name = 'half-written', sequence = 99")
        db.execute("CREATE TABLE filler (text TEXT)")
        db.executemany("INSERT INTO filler VALUES (?)", [("half written " * 100,)] * 200)
        assert aside.read_bytes()[: len(committed)] != committed
        for suffix in ("", "-journal"):
            content = aside.with_name(aside.name + suffix).read_bytes()
            path.with_name(path.name + suffix).write_bytes(content)
    aside.unlink()


@contextmanager
def held_without_sharing(path: Path) -> Iterator[None]:
    """Another program has the file open and lets nobody else in."""
    handle = _winapi.CreateFile(str(path), _winapi.GENERIC_READ, 0, 0, _winapi.OPEN_EXISTING, 0, 0)
    try:
        yield
    finally:
        _winapi.CloseHandle(handle)


@contextmanager
def held_by_another_program(data_dir: Path) -> Iterator[None]:
    """Another program uses the data; `PermissionError` when one already does. Windows gives
    the lock to one open file, so a second one in this process stands for another process."""
    with (data_dir / "app.lock").open("ab") as file:
        file.seek(0)
        msvcrt.locking(file.fileno(), msvcrt.LK_NBLCK, 1)
        try:
            yield
        finally:
            file.seek(0)
            msvcrt.locking(file.fileno(), msvcrt.LK_UNLCK, 1)
