"""The work of the child process that reads one backup (docs/modules/sync.md → Looking into a
backup (S9a)): the copy goes into its database in memory, is brought up to date there, and every
record comes out as JSON. The app starts it through `adapters.backup_reader` and never runs this
itself."""

from __future__ import annotations

import json
import sqlite3
from enum import StrEnum
from typing import Any, BinaryIO
from uuid import UUID

from django.conf import settings
from django.core.management import call_command
from django.db import connection
from django.db.migrations.recorder import MigrationRecorder

from apps.sync import adapters, records
from apps.sync.models import Machine
from shared.ids import SEED_REV
from shared.plain_json import encode
from shared.sqlite_errors import is_damage


class OnlyForTheApp(Exception):
    """Started with the settings of an app: the copy would take the place of its database."""


class CopyProblem(StrEnum):
    DAMAGED = "damaged"
    NEWER = "newer"


def read_copy(source: BinaryIO) -> str:
    """The answer to the app: `{"problem": …}`, or `{"machine": [name, id], "records": [[kind, id,
    record], …]}`. Anything else that goes wrong surfaces."""
    if not getattr(settings, "BACKUP_COPY", False):
        raise OnlyForTheApp
    if not _load(source.read()):
        return json.dumps({"problem": CopyProblem.DAMAGED})
    if adapters.is_from_newer_app(MigrationRecorder(connection).applied_migrations()):
        return json.dumps({"problem": CopyProblem.NEWER})
    machine = Machine.objects.values_list("name", "machine_id").get()
    before = records.record_ids()
    call_command("migrate", interactive=False, verbosity=0)
    found = [
        [entity, entity_id, record]
        for entity, entity_id, record in records.every_record()
        if _was_in_backup(record, entity_id, before=before.get(entity))
    ]
    return json.dumps(
        {"machine": machine, "records": found},
        default=encode,
        ensure_ascii=False,
        separators=(",", ":"),
    )


def _was_in_backup(record: dict[str, Any], entity_id: UUID, *, before: set[UUID] | None) -> bool:
    """Leave out what only the migrations added; `before`: the ids its table had, None without the
    table. A new table may take over the owner's own data from an older one, and that counts as
    theirs. Its starting rows do not: the backup never held them, so one that the owner has deleted
    since would look lost. Only those have the fixed `SEED_REV`."""
    if before is None:
        return records.record_rev(record) != SEED_REV
    return entity_id in before


def _load(data: bytes) -> bool:
    """Make `data` this process's database; False when it is no whole database."""
    connection.ensure_connection()
    db = connection.connection
    assert db is not None  # noqa: S101 - just connected; tells the type checker
    try:
        db.deserialize(data)
        whole: bool = db.execute("PRAGMA integrity_check").fetchall() == [("ok",)]
    except sqlite3.Error as error:
        if not is_damage(error):
            raise
        return False
    return whole
