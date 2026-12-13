from __future__ import annotations

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.knowledge import selectors
from apps.knowledge.models import NOTE_BODY_MAX, Note
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode, Sensitivity


class InvalidNoteBody(VaultError, ValueError):
    public_message = "Nội dung dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú."


def clean_body(text: object) -> str:
    if not isinstance(text, str):
        raise InvalidNoteBody
    cleaned = unicodedata.normalize("NFC", text).replace("\r\n", "\n").replace("\r", "\n").strip()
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
    if not names:
        raise vault.InvalidName
    vault.refuse_public_pin(mode=mode, current=None, new=sensitivity_override)
    note = vault.create_entry(
        Note, now=now, body=clean_body(body), nsfw=nsfw, sensitivity_override=sensitivity_override
    )
    vault.ensure_still_visible(note.pk, mode=mode)
    vault.add_names(note.pk, names, mode=mode, now=now)
    return selectors.get_note(note.pk, mode=mode)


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
