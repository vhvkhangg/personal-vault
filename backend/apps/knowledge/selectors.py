from __future__ import annotations

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from uuid import UUID

from django.db.models import OuterRef, QuerySet, Subquery

from apps.knowledge.models import Note, NoteLink
from apps.vault import selectors as vault
from apps.vault.models import EntryName
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key


@dataclass(frozen=True)
class LinkedNote:
    """The other end of a link."""

    id: UUID
    title: str


@dataclass(frozen=True)
class FoundNote(LinkedNote):
    """The note a link leads to."""

    several: tuple[UUID, ...] = ()  # every note with that name, when there is more than one


@dataclass(frozen=True)
class SharedTitle:
    name: str
    count: int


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


def note_bodies(ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, str]:
    notes = vault.visible(Note.objects.filter(pk__in=ids), mode=mode)
    return dict(notes.values_list("pk", "body"))


# --- links between notes (docs/modules/small-gaps.md → 2. Notes → Links) --------------------


def _links(*, mode: PrivacyMode) -> QuerySet[NoteLink]:
    """The links written in live notes this mode sees."""
    return vault.visible_children(NoteLink.objects.all(), mode=mode, owner="note")


def find_linked(targets: Collection[str], *, mode: PrivacyMode) -> dict[str, FoundNote]:
    """The live note each normalised name leads to: one with that title, else one with that
    other name; of several the most recently updated, then the highest id. One query."""
    title = EntryName.objects.filter(entry=OuterRef("entry"), is_primary=True).values("text")
    names = EntryName.objects.filter(entry__kind=Note.entry_kind(), normalized__in=set(targets))
    rows = (
        vault.visible_children(names, mode=mode)
        .annotate(title=Subquery(title[:1]))
        .order_by("-is_primary", "-entry__updated_at", "-entry_id")
        .values_list("normalized", "is_primary", "entry_id", "title")
    )
    by_name: dict[str, list[tuple[bool, UUID, str]]] = {}
    for normalized, is_primary, note_id, text in rows:
        same_name = by_name.setdefault(normalized, [])
        if not same_name or same_name[0][0] == is_primary:  # titles hide other names
            same_name.append((is_primary, note_id, text or ""))
    return {
        normalized: FoundNote(
            same_name[0][1],
            same_name[0][2],
            tuple(note_id for _, note_id, _ in same_name) if len(same_name) > 1 else (),
        )
        for normalized, same_name in by_name.items()
    }


def outgoing(note: Note, *, mode: PrivacyMode) -> list[FoundNote]:
    """The notes this one links to, each once, in the order of the text."""
    links = _links(mode=mode).filter(note=note).order_by("order")
    targets = list(links.values_list("target", flat=True))
    found = find_linked(targets, mode=mode)
    return list({found[name].id: found[name] for name in targets if name in found}.values())


def backlinks(note: Note, *, mode: PrivacyMode) -> list[LinkedNote]:
    """The other notes with a link that leads to this one now, by title."""
    names = list(vault.list_names(note.pk, mode=mode).values_list("normalized", flat=True))
    found = find_linked(names, mode=mode)
    leading_here = [name for name in names if name in found and found[name].id == note.pk]
    links = _links(mode=mode).filter(target__in=leading_here).exclude(note=note)
    notes = vault.entry_rows(Note.objects.filter(pk__in=links.values("note")), mode=mode)
    rows = [
        LinkedNote(note_id, title or "")
        for note_id, title in notes.values_list("pk", vault.PRIMARY_NAME)
    ]
    return sorted(rows, key=lambda row: (vietnamese_sort_key(row.title), row.id))


def shared_titles(note: Note, *, mode: PrivacyMode) -> list[SharedTitle]:
    """The names some note links to that could mean this note or another one."""
    names = list(vault.list_names(note.pk, mode=mode).values_list("text", "normalized"))
    found = find_linked([normalized for _, normalized in names], mode=mode)
    shared = {
        normalized: len(hit.several) for normalized, hit in found.items() if note.pk in hit.several
    }
    links = _links(mode=mode).filter(target__in=shared)
    linked = set(links.values_list("target", flat=True).distinct())
    return [
        SharedTitle(text, shared[normalized]) for text, normalized in names if normalized in linked
    ]


def linking_count(normalized: str, *, mode: PrivacyMode) -> int:
    """How many notes have a link with this name; a note that links to itself counts too."""
    links = _links(mode=mode).filter(target=normalized)
    return links.values("note").distinct().count()
