"""The note's own body for the vault search document."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.knowledge.models import Note

if TYPE_CHECKING:
    from apps.vault.models import Entry


def note_text(entry: Entry) -> Iterable[str]:
    row = Note.objects.filter(pk=entry.pk).values_list("body").first()
    return row or ()
