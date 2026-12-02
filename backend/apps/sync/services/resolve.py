"""Resolving a conflict (docs/modules/sync.md → Slice 5): the owner keeps this machine's
version or takes the other machine's, for the whole record.

Either choice is one transaction: the record here becomes the chosen version with a new
rev (absent stays absent), and one outbox change based on the **incoming rev** carries it
to the other machine, which is at that rev and so applies it by the slice 4 rule (and
closes its own conflict on the record, if it has one). Resolving never un-hides.

The conflict holds the other machine's record, PRIVATE ones too: these functions hide
their locals from Django's error reports. Logs and errors carry ids and fixed texts only.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError
from django.views.decorators.debug import sensitive_variables

from apps.sync.models import Conflict, ConflictClosed, Tombstone
from apps.vault import services as vault
from apps.vault.replica import (
    Prepared,
    RefusedRecord,
    SyncOperation,
    current_shapes,
    delete_received,
    hide_as_there,
    link_exists,
    local_rev,
    prepare_received,
    restamp,
    write_chosen,
)
from shared.ids import new_id
from shared.privacy import PrivacyMode

logger = logging.getLogger("sync.resolve")


class ResolveError(Exception):
    """A conflict was not resolved; nothing changed. `message` is a fixed text."""

    message = "chưa giải quyết được"


class ConflictNotFound(ResolveError):
    message = "không tìm thấy xung đột"


class ConflictStale(ResolveError):
    message = "bản ghi vừa thay đổi hoặc xung đột đã đóng, xem lại"


class CannotTake(ResolveError):
    """The other machine's version cannot be written here as things stand."""


class TakeMissingLink(CannotTake):
    message = (
        "chưa lấy được: thiếu bản ghi liên kết ở máy này; chờ bản ghi đó, hoặc giữ bản máy này"
    )


class TakeClash(CannotTake):
    message = (
        "chưa lấy được: trùng hoặc vướng một bản ghi ở máy này; đổi hoặc xoá bản ghi đó"
        " trước, hoặc giữ bản máy này"
    )


class IncomingRefused(ResolveError):
    """The stored version no longer fits this app (it was checked on arrival)."""

    message = "bản máy kia có dữ liệu app này không nhận"


@dataclass(frozen=True)
class Seen:
    """The revs the conflict page showed: this machine's (None: absent) and the incoming
    one. A resolution goes ahead only while both are still current."""

    here: UUID | None
    there: UUID


@dataclass(frozen=True)
class _Open:
    conflict: Conflict
    incoming: dict[str, Any]
    incoming_rev: UUID
    present: bool  # the record is here now


def _rev_here(entity: str, entity_id: UUID) -> tuple[bool, UUID | None]:
    present, rev = local_rev(entity, entity_id)
    return present, rev if present else None


@sensitive_variables()
def _open(conflict_id: UUID, *, mode: PrivacyMode, seen: Seen) -> _Open:
    """The conflict, still open and still as the page showed it (inside the IMMEDIATE
    transaction, so nothing can change it before the choice is written)."""
    if mode is not PrivacyMode.PRIVATE:
        raise ConflictNotFound  # a PRIVATE-mode action: hidden, like a hidden id
    conflict = Conflict.objects.filter(pk=conflict_id).first()
    if conflict is None:
        raise ConflictNotFound
    incoming = conflict.incoming_item()
    present, here = _rev_here(conflict.entity, conflict.entity_id)
    incoming_rev = UUID(incoming["rev"])
    if conflict.closed_at is not None or (here, incoming_rev) != (seen.here, seen.there):
        raise ConflictStale
    return _Open(conflict, incoming, incoming_rev, present)


@sensitive_variables()
def _prepared(found: _Open) -> Prepared:
    conflict = found.conflict
    try:
        return prepare_received(conflict.entity, conflict.entity_id, found.incoming_rev,
                                found.incoming["record"], current_shapes())  # fmt: skip
    except RefusedRecord:
        raise IncomingRefused from None


def _finish(found: _Open, *, rev: UUID, operation: SyncOperation, how: ConflictClosed,
            now: datetime) -> None:  # fmt: skip
    """Send the result based on the incoming rev, and close the conflict."""
    conflict = found.conflict
    vault.record_resolution(conflict.entity, conflict.entity_id, base_rev=found.incoming_rev,
                            rev=rev, operation=operation, now=now)  # fmt: skip
    # The resolution's own outbox change now gives this machine's rev of the record.
    Tombstone.objects.filter(entity=conflict.entity, entity_id=conflict.entity_id).delete()
    Conflict.objects.filter(pk=conflict.pk).update(closed_at=now, closed_how=how)
    logger.info("conflict %s resolved: %s", conflict.pk, how)


@sensitive_variables()
def keep_here(conflict_id: UUID, *, mode: PrivacyMode, seen: Seen, now: datetime) -> None:
    """This machine's version wins on both machines (absent here: deleted there)."""
    with transaction.atomic():
        found = _open(conflict_id, mode=mode, seen=seen)
        rev = new_id()
        if not found.present:
            _finish(found, rev=rev, operation=SyncOperation.TOMBSTONE,
                    how=ConflictClosed.KEPT_HERE, now=now)  # fmt: skip
            return
        if found.incoming["record"] is not None:
            hide_as_there(_prepared(found))  # the other machine's hide, again: never un-hide
        restamp(found.conflict.entity, found.conflict.entity_id, rev=rev)
        _finish(found, rev=rev, operation=SyncOperation.UPSERT, how=ConflictClosed.KEPT_HERE,
                now=now)  # fmt: skip


@sensitive_variables()
def take_there(conflict_id: UUID, *, mode: PrivacyMode, seen: Seen, now: datetime) -> None:
    """The other machine's version wins on both machines (a tombstone: deleted here)."""
    with transaction.atomic():
        found = _open(conflict_id, mode=mode, seen=seen)
        rev = new_id()
        if found.incoming["record"] is None:
            _delete_here(found)
            operation = SyncOperation.TOMBSTONE
        else:
            _write_there(found, rev=rev)
            operation = SyncOperation.UPSERT
        _finish(found, rev=rev, operation=operation, how=ConflictClosed.TOOK_THERE, now=now)


def _delete_here(found: _Open) -> None:
    conflict = found.conflict
    try:
        with transaction.atomic():
            delete_received(conflict.entity, conflict.entity_id)
    except ProtectedError, RestrictedError:
        raise TakeClash from None


@sensitive_variables()
def _write_there(found: _Open, *, rev: UUID) -> None:
    prepared = _prepared(found)
    if not all(link_exists(link) for link in prepared.links):
        raise TakeMissingLink
    try:
        with transaction.atomic():
            write_chosen(prepared, rev=rev)
    except IntegrityError, ProtectedError, RestrictedError:
        raise TakeClash from None
