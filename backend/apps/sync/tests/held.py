"""Test helpers for choosing per field: a conflict as apply leaves it, and the owner's choices
as the page sends them."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from apps.sync import comparison, selectors, services
from apps.sync.models import Conflict, ConflictKind
from apps.sync.tests.laptop import NOW, item, record_now, with_rev
from apps.vault.models import ENTRY_ENTITY
from shared.ids import new_id
from shared.plain_json import encode
from shared.privacy import PrivacyMode

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
MARK = f"{ENTRY_ENTITY}.nsfw"
MOMENT = f"{ENTRY_ENTITY}.updated_at"
CHOSEN_AT = datetime(2026, 12, 20, 9, tzinfo=UTC)


def record_of(entity: str, entity_id: UUID) -> dict[str, Any]:
    """The record here now, for the laptop to change before `hold` sends it."""
    record = record_now(entity, entity_id)
    assert record is not None
    return record


def hold(entity: str, entity_id: UUID, record: dict[str, Any] | None) -> Conflict:
    """The laptop's version of a record that both machines changed, waiting for the owner."""
    rev = new_id()
    sent = item(
        entity, entity_id, base=new_id(), rev=rev,
        record=None if record is None else with_rev(record, rev),
        operation="tombstone" if record is None else "upsert",
    )  # fmt: skip
    return Conflict.objects.create(
        entity=entity, entity_id=entity_id, kind=ConflictKind.BOTH_EDITED, machine="laptop",
        sequence=1, incoming=json.dumps(sent, default=encode), detected_at=NOW,
    )  # fmt: skip


def detail_of(conflict: Conflict, *, mode: PrivacyMode = PRIVATE) -> selectors.ConflictDetail:
    detail = selectors.conflict_detail(conflict.pk, mode=mode)
    assert detail is not None
    return detail


def seen(conflict: Conflict, *, mode: PrivacyMode = PRIVATE) -> services.Seen:
    detail = detail_of(conflict, mode=mode)
    return services.Seen(
        here=detail.here_rev, there=detail.there_rev, new_here=detail.new_here_digest,
        nsfw=detail.here_nsfw,
    )  # fmt: skip


def picks(conflict: Conflict, *there: str, mode: PrivacyMode = PRIVATE) -> dict[str, services.Side]:
    """A side for every choice the page offers: the laptop's for `there`, ours for the others."""
    offered = comparison.choices_of(detail_of(conflict, mode=mode).rows)
    assert offered >= set(there)
    return {
        choice: services.Side.THERE if choice in there else services.Side.HERE for choice in offered
    }


def settle(conflict: Conflict, *there: str, mode: PrivacyMode = PRIVATE) -> list[str]:
    return services.resolve_by_field(
        conflict.pk, mode=mode, seen=seen(conflict, mode=mode),
        picks=picks(conflict, *there, mode=mode), now=CHOSEN_AT,
    )  # fmt: skip


def form(conflict: Conflict, *there: str, mode: PrivacyMode = PRIVATE) -> dict[str, str]:
    """What the page's form posts with those choices."""
    shown = seen(conflict, mode=mode)
    return {
        "here_rev": str(shown.here), "there_rev": str(shown.there), "new_here": shown.new_here,
        "here_nsfw": "1" if shown.nsfw else "",
        **{f"pick-{choice}": side for choice, side in picks(conflict, *there, mode=mode).items()},
    }  # fmt: skip
