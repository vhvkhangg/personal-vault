from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from django.db.models import QuerySet

from apps.knowledge.models import Note
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode


def list_notes(
    *, mode: PrivacyMode, tag_ids: Sequence[UUID] = (), favorite: bool | None = None
) -> QuerySet[Note]:
    notes = Note.objects.order_by("-updated_at", "-created_at", "-id")
    if favorite is not None:
        notes = notes.filter(favorite=favorite)
    return vault.entry_rows(notes, mode=mode, tag_ids=tag_ids)


def get_note(entry_id: UUID, *, mode: PrivacyMode) -> Note:
    note = vault.entry_rows(Note.objects.filter(pk=entry_id), mode=mode).first()
    if note is None:
        raise vault.EntryNotFound
    return note
