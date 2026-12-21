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

from django.db import DatabaseError, IntegrityError, transaction
from django.db.models import ProtectedError, RestrictedError
from django.views.decorators.debug import sensitive_variables

from apps.sync import selectors
from apps.sync.models import (
    Conflict,
    ConflictClosed,
    Machine,
    Tombstone,
    merge_took_map,
    new_here_digest,
    outbox_took,
    took_map,
)
from apps.sync.services.apply import (
    close_took_conflicts,
    deleted_here,
    enforce_pending_hides,
    open_upsert_conflicts,
    resend_dependents,
    retry_held,
)
from apps.sync.services.lost import record_applied_change
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.replica import (
    Prepared,
    RefusedRecord,
    current_shapes,
    delete_not_sent,
    delete_received,
    hide_as_there,
    hide_entry,
    link_exists,
    local_rev,
    prepare_received,
    restamp,
    without_links,
    write_chosen,
)
from shared.ids import new_id
from shared.privacy import PrivacyMode

SyncOperation = vault.SyncOperation

logger = logging.getLogger("sync.resolve")


class ResolveError(Exception):
    """A conflict was not resolved; nothing changed. `public_message` is fixed text."""

    public_message = "Chưa giải quyết được xung đột này."


class ConflictNotFound(ResolveError):
    public_message = "Không tìm thấy xung đột này."


class ConflictStale(ResolveError):
    public_message = "Bản ghi vừa thay đổi hoặc xung đột đã đóng. Xem lại rồi chọn lại."


class CannotTake(ResolveError):
    """The other machine's version cannot be written here as things stand."""


class TakeMissingLink(CannotTake):
    public_message = (
        "Chưa lấy được bản máy kia: thiếu một bản ghi mà nó liên kết tới. "
        "Nếu bản ghi đó cũng đang chờ trong danh sách xung đột, hãy xử lý nó trước; "
        "nếu không, chờ nó đồng bộ về rồi chọn lại."
    )


class TakeDeleteNotSent(CannotTake):
    public_message = (
        "Chưa lấy được bản máy kia: máy này vừa xóa bản ghi và chưa gửi đi. "
        "Đồng bộ trước rồi chọn lại."
    )


class TakeLinkDeleted(CannotTake):
    public_message = (
        "Chưa lấy được bản máy kia: nó liên kết tới một bản ghi đã xóa ở máy này. "
        "Chọn “Giữ bản máy này” để xóa nó ở máy kia."
    )


class TakeClash(CannotTake):
    public_message = (
        "Chưa lấy được bản máy kia: nó trùng hoặc vướng một bản ghi ở máy này. "
        "Sửa hoặc xóa bản ghi đó trước, hoặc chọn “Giữ bản máy này”."
    )


class IncomingRefused(ResolveError):
    """The stored version no longer fits this app (it was checked on arrival)."""

    public_message = "Bản máy kia có dữ liệu mà app này không nhận, nên chỉ giữ được bản máy này."


@dataclass(frozen=True)
class Seen:
    """The revs and new-here digest the conflict page showed: this machine's (None: absent),
    the incoming one, and the digest of new-here records a delete would remove. A resolution
    goes ahead only while all three are still current."""

    here: UUID | None
    there: UUID
    new_here: str = ""


@dataclass(frozen=True)
class _Open:
    conflict: Conflict
    incoming: dict[str, Any]
    incoming_rev: UUID
    present: bool  # the record is here now
    deleted_here: bool  # absent, and this machine knows it deleted it


@sensitive_variables()
def _open(conflict_id: UUID, *, mode: PrivacyMode, seen: Seen) -> _Open:
    """The conflict, still open and still as the page showed it (inside the IMMEDIATE
    transaction, so nothing can change it before the choice is written)."""
    conflict = selectors.get_conflict(conflict_id, mode=mode)
    if conflict is None:
        raise ConflictNotFound  # PUBLIC mode included: hidden, like a hidden id
    incoming = conflict.incoming_item()
    present, rev = local_rev(conflict.entity, conflict.entity_id)
    here = rev if present else None
    incoming_rev = UUID(incoming["rev"])
    digest = (
        new_here_digest(
            (dep.entity, dep.entity_id, dep.rev)
            for dep in selectors.new_here_for_conflict(conflict, mode=mode)
        )
        if present and incoming["record"] is None
        else ""
    )
    if conflict.closed_at is not None or (here, incoming_rev, digest) != (
        seen.here,
        seen.there,
        seen.new_here,
    ):
        raise ConflictStale
    deleted = not present and deleted_here(conflict.entity, conflict.entity_id)
    return _Open(conflict, incoming, incoming_rev, present, deleted)


def _absent_took(entity: str, entity_id: UUID) -> list[dict[str, str]]:
    """Reuse the delete list of the tombstone that made this record absent here."""
    applied = Tombstone.objects.filter(entity=entity, entity_id=entity_id).first()
    _, outbox_rev = local_rev(entity, entity_id)
    rev_here = applied.rev if applied is not None else outbox_rev
    if rev_here is None:
        return []
    outbox = (
        vault_selectors.list_changes(mode=PrivacyMode.PRIVATE)
        .filter(
            entity=entity,
            entity_id=entity_id,
            operation=SyncOperation.TOMBSTONE,
            rev=rev_here,
        )
        .first()
    )
    return outbox_took(
        merge_took_map(
            outbox.took if outbox is not None else None,
            applied.took if applied is not None else None,
        )
    )


@sensitive_variables()
def _prepared(found: _Open) -> Prepared:
    """The other machine's version as rows, or RefusedRecord (it was checked on arrival;
    only a later app change can refuse it now)."""
    conflict = found.conflict
    return prepare_received(conflict.entity, conflict.entity_id, found.incoming_rev,
                            found.incoming["record"], current_shapes())  # fmt: skip


@sensitive_variables()
def _finish(
    found: _Open,
    *,
    rev: UUID,
    operation: SyncOperation,
    how: ConflictClosed,
    now: datetime,
    took: list[dict[str, str]] | None = None,
) -> None:
    """Send the result based on the incoming rev, and close the conflict."""
    conflict = found.conflict
    vault.record_resolution(
        conflict.entity,
        conflict.entity_id,
        base_rev=found.incoming_rev,
        rev=rev,
        operation=operation,
        now=now,
        took=took,
    )
    # The resolution's own outbox change now gives this machine's rev of the record.
    Tombstone.objects.filter(entity=conflict.entity, entity_id=conflict.entity_id).delete()
    Conflict.objects.filter(pk=conflict.pk).update(closed_at=now, closed_how=how)
    logger.info("conflict %s resolved: %s", conflict.pk, how)


@sensitive_variables()
def keep_here(conflict_id: UUID, *, mode: PrivacyMode, seen: Seen, now: datetime) -> None:
    """This machine's version wins on both machines (absent here: deleted there)."""
    with transaction.atomic():
        found = _open(conflict_id, mode=mode, seen=seen)
        conflict, rev = found.conflict, new_id()
        if not found.present:
            took = _absent_took(conflict.entity, conflict.entity_id)
            _finish(
                found,
                rev=rev,
                operation=SyncOperation.TOMBSTONE,
                how=ConflictClosed.KEPT_HERE,
                now=now,
                took=took,
            )
            return
        _keep_hidden(found)
        restamp(conflict.entity, conflict.entity_id, rev=rev)
        _finish(found, rev=rev, operation=SyncOperation.UPSERT, how=ConflictClosed.KEPT_HERE,
                now=now)  # fmt: skip
        if found.incoming["record"] is None:
            # Brought back on the other machine: what its delete took with it goes too.
            resend_dependents(conflict.entity, conflict.entity_id, now=now)


@sensitive_variables()
def _keep_hidden(found: _Open) -> None:
    """Never un-hide: the other machine's hide again (the owner may have shown the record
    here since); a version deleted there, or one this app no longer reads, has an
    unknown sensitivity: PRIVATE (fail closed)."""
    conflict = found.conflict
    if found.incoming["record"] is None:
        hide_entry(conflict.entity, conflict.entity_id)
        return
    try:
        hide_as_there(_prepared(found))
    except RefusedRecord:
        hide_entry(conflict.entity, conflict.entity_id)


@sensitive_variables()
def take_there(conflict_id: UUID, *, mode: PrivacyMode, seen: Seen, now: datetime) -> None:
    """The other machine's version wins on both machines (a tombstone: deleted here)."""
    with transaction.atomic():
        found = _open(conflict_id, mode=mode, seen=seen)
        rev = new_id()
        took: list[dict[str, str]] | None = None
        if found.incoming["record"] is None:
            took = vault_selectors.Dependent.as_took(
                vault_selectors.deleted_dependents(
                    found.conflict.entity, found.conflict.entity_id, mode=mode
                )
            )
            _delete_here(found)
            close_took_conflicts(took_map(found.incoming.get("took")), now=now)
            operation = SyncOperation.TOMBSTONE
        else:
            _write_there(found, rev=rev)
            operation = SyncOperation.UPSERT
        _finish(
            found,
            rev=rev,
            operation=operation,
            how=ConflictClosed.TOOK_THERE,
            now=now,
            took=took,
        )
        if operation == SyncOperation.UPSERT:
            enforce_pending_hides()
        conflict, incoming = found.conflict, found.incoming
        if not Machine.objects.filter(name=conflict.machine).exists():
            record_applied_change(
                machine=conflict.machine,
                sequence=conflict.sequence,
                entity=conflict.entity,
                entity_id=conflict.entity_id,
                revisions=(
                    incoming["base_rev"],
                    *incoming.get("earlier_revs", []),
                    found.incoming_rev,
                ),
            )
    try:
        retry_held(now=now)  # records held back for a link to this one may apply now
    except DatabaseError:  # the take is done; they are tried again at the next apply
        logger.warning("records held back not retried after conflict %s", conflict_id)


@sensitive_variables()
def _delete_here(found: _Open) -> None:
    conflict = found.conflict
    try:
        with transaction.atomic():
            delete_received(conflict.entity, conflict.entity_id)
    except IntegrityError, ProtectedError, RestrictedError:
        raise TakeClash from None


@sensitive_variables()
def _write_there(found: _Open, *, rev: UUID) -> None:
    conflict = found.conflict
    if found.deleted_here and delete_not_sent(conflict.entity, conflict.entity_id):
        # Its cascade here (links deleted or set to null) travels with nothing of its
        # own: once the delete has reached the other machine, bringing it back there
        # sends those links again (apply → resend_dependents).
        raise TakeDeleteNotSent
    try:
        prepared = _prepared(found)
    except RefusedRecord:
        raise IncomingRefused from None
    missing = frozenset(link for link in prepared.links if not link_exists(link))
    if missing:
        waiting = open_upsert_conflicts()
        deleted = frozenset(
            link
            for link in missing
            if (link.entity, link.pk) not in waiting and deleted_here(link.entity, link.pk)
        )
        if missing - deleted:
            raise TakeMissingLink
        # Deleted here: that delete reaches the other machine and cascades there, so the
        # version taken is the one that will remain.
        cut = without_links(prepared, deleted)
        if cut is None:
            raise TakeLinkDeleted
        prepared = cut
    try:
        with transaction.atomic():
            write_chosen(prepared, rev=rev, hidden_here=found.deleted_here)
    except IntegrityError, ProtectedError, RestrictedError:
        raise TakeClash from None
