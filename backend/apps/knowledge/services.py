from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.knowledge import selectors
from apps.knowledge.models import NOTE_BODY_MAX, Note
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode, Sensitivity
from shared.text import clean_multiline


class InvalidNoteBody(VaultError, ValueError):
    public_message = "Nội dung dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú."


def clean_body(text: object) -> str:
    if not isinstance(text, str):
        raise InvalidNoteBody
    cleaned = clean_multiline(text)
    if len(cleaned) > NOTE_BODY_MAX:
        raise InvalidNoteBody
    return cleaned


@transaction.atomic
def create_note(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    body: str = "",
    nsfw: bool = False,
    sensitivity_override: Sensitivity | None = None,
) -> Note:
    entry_id = vault.create_named_entry(
        Note,
        mode=mode,
        now=now,
        names=names,
        body=clean_body(body),
        nsfw=nsfw,
        sensitivity_override=sensitivity_override,
    )
    return selectors.get_note(entry_id, mode=mode)


@transaction.atomic
def update_note(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Note:
    note = selectors.get_note(entry_id, mode=mode)
    if set(changes) - {"body"}:
        raise InvalidNoteBody
    if "body" not in changes:
        return note
    body = clean_body(changes["body"])
    if note.body != body:
        note.body = body
        vault.save_with_stamp(note, now=now, fields=["body"])
        vault.ensure_still_visible(entry_id, mode=mode)
    return note
