"""Keep the links of a note in step with its text (docs/modules/small-gaps.md → 2. Notes).

`refresh_links` runs wherever `vault.indexing` does: a write, a received record, a restore
and a rebuild all pass through it.
"""

from __future__ import annotations

from uuid import UUID

from django.db import transaction

from apps.knowledge.models import Note, NoteLink
from apps.knowledge.selectors import linking_count
from apps.vault.index_hooks import IndexedEntry
from apps.vault.models import NAME_MAX_LENGTH
from shared.markdown import ParsedLink, parse_page
from shared.privacy import PrivacyMode
from shared.text import normalize_name


def linked_name(link: ParsedLink) -> str | None:
    """The normalised name a `[[…]]` asks for; None when it can be no note's name."""
    if link.markdown:
        return None
    name = normalize_name(link.target)
    return name if 0 < len(name) <= NAME_MAX_LENGTH else None


def refresh_links(indexed: IndexedEntry) -> None:
    if indexed.kind != Note.entry_kind():
        return
    # Every note, in the trash too: selectors decide which links count.
    body = Note.objects.filter(pk=indexed.id).values_list("body", flat=True).first()
    if body is None:
        return
    targets = [name for link in parse_page(body).links if (name := linked_name(link))]
    rows = NoteLink.objects.filter(note_id=indexed.id)
    if list(rows.order_by("order").values_list("target", flat=True)) == targets:
        return
    with transaction.atomic():
        rows.delete()
        NoteLink.objects.bulk_create(
            NoteLink(note_id=indexed.id, target=target, order=order)
            for order, target in enumerate(targets, start=1)
        )


def keep_linked_title(_note_id: UUID, normalized: str) -> bool:
    """A renamed note keeps the old title while a note, itself included, links to it."""
    # A keeper is told no mode, and unknown means PUBLIC. Notes are never NSFW.
    return linking_count(normalized, mode=PrivacyMode.PUBLIC) > 0
