"""Entry lists and the trash (docs/modules/vault.md → Slices 3 and 6)."""

from __future__ import annotations

from collections.abc import Collection, Sequence
from uuid import UUID

from django.apps import apps
from django.db.models import QuerySet

from apps.vault import entry_statuses
from apps.vault.kinds import REGISTRY
from apps.vault.models import Entry
from apps.vault.selectors.outbox import ENTRY_ENTITY, deleted_dependents
from apps.vault.selectors.tags import _with_and_without_tags
from apps.vault.selectors.tokens import state_token
from apps.vault.selectors.visibility import (
    PRIMARY_NAME,
    EntryNotFound,
    _with_entry_fields,
    entry_rows,
    in_trash,
    visible,
)
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key


def kind_label(kind: str) -> str:
    try:
        name = str(apps.get_model(kind)._meta.verbose_name)
    except LookupError, ValueError:
        return "Mục"
    return name[:1].upper() + name[1:]


def picker_entries(*, mode: PrivacyMode, exclude_kinds: Sequence[str] = ()) -> list[Entry]:
    rows = entry_rows(Entry.objects.exclude(kind__in=exclude_kinds).order_by("pk"), mode=mode)
    return sorted(
        rows, key=lambda entry: vietnamese_sort_key(getattr(entry, PRIMARY_NAME, None) or "")
    )


def list_entries(
    *, mode: PrivacyMode, tag_ids: Sequence[UUID] = (), only_nsfw: bool = False
) -> QuerySet[Entry]:
    """Entries visible in `mode`, newest first; with `tag_ids`, only entries having all."""
    entries = Entry.objects.order_by("-created_at", "-id")
    return entry_rows(entries, mode=mode, tag_ids=tag_ids, only_nsfw=only_nsfw)


def entries_that_fit(
    *,
    mode: PrivacyMode,
    kinds: Collection[str] = (),
    exclude_kinds: Collection[str] = (),
    tag_ids: Collection[UUID] = (),
    without_tag_ids: Collection[UUID] = (),
    rating_from: int | None = None,
    favorite: bool = False,
    statuses: Collection[str] = (),
) -> QuerySet[Entry]:
    """The live entries this mode sees that meet every condition given; an empty one asks
    nothing. No entry when the mode does not see one of the tags, wanted or not."""
    entries = Entry.objects.exclude(kind__in=exclude_kinds).order_by("pk")
    if kinds:
        entries = entries.filter(kind__in=kinds)
    if rating_from is not None:
        entries = entries.filter(rating__gte=rating_from)
    if favorite:
        entries = entries.filter(favorite=True)
    if statuses:
        entries = entries.filter(entry_statuses.has_one_of(statuses))
    entries = _with_and_without_tags(entries, wanted=tag_ids, unwanted=without_tag_ids, mode=mode)
    return entry_rows(entries, mode=mode)


def entry_kinds() -> list[str]:
    """Every kind a module registered."""
    return sorted(REGISTRY)


def entry_status_choices() -> dict[str, str]:
    """Every status an entry of some kind can have, value → label."""
    return entry_statuses.choices()


def list_trash(
    *, mode: PrivacyMode, only_nsfw: bool = False, kind: str | None = None
) -> QuerySet[Entry]:
    """Trashed entries visible in `mode`, newest deletion first."""
    entries = Entry.objects.order_by("-deleted_at", "-id")
    if kind is not None:
        entries = entries.filter(kind=kind)
    return _with_entry_fields(in_trash(entries, mode=mode, only_nsfw=only_nsfw))


def count_trash(*, mode: PrivacyMode, kind: str | None = None) -> int:
    """How many trashed entries are visible in `mode`, optionally narrowed to `kind`."""
    entries = in_trash(Entry.objects.all(), mode=mode)
    if kind is not None:
        entries = entries.filter(kind=kind)
    return entries.count()


def trash_entry_kinds(*, mode: PrivacyMode) -> list[str]:
    """Distinct non-empty kinds of trashed entries visible in `mode`."""
    kinds = in_trash(Entry.objects.all(), mode=mode).exclude(kind="").values_list("kind", flat=True)
    return sorted(set(kinds))


def _dependent_parts(entry_id: UUID, *, mode: PrivacyMode) -> list[tuple[str, UUID, UUID]]:
    deps = deleted_dependents(ENTRY_ENTITY, entry_id, mode=mode)
    return sorted(
        ((dep.entity, dep.entity_id, dep.rev) for dep in deps),
        key=lambda item: (item[0], str(item[1])),
    )


def entry_purge_token(entry: Entry, *, mode: PrivacyMode) -> str:
    """State token for "Xóa hẳn": the entry and every visible record deleted with it."""
    parts: list[tuple[object, ...]] = [(ENTRY_ENTITY, entry.pk, entry.rev, entry.nsfw)]
    parts.extend(_dependent_parts(entry.pk, mode=mode))
    return state_token(parts)


def trash_entries_summary(*, mode: PrivacyMode) -> tuple[int, str]:
    """Count and state token of every trashed entry visible in `mode` and its visible
    cascaded dependents."""
    rows = list(
        in_trash(Entry.objects.all(), mode=mode).order_by("id").values_list("id", "rev", "nsfw")
    )
    parts: list[tuple[object, ...]] = []
    for entry_id, rev, nsfw in rows:
        parts.append((ENTRY_ENTITY, entry_id, rev, nsfw))
        parts.extend(_dependent_parts(entry_id, mode=mode))
    return len(rows), state_token(parts)


def get_entry_or_trashed(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    """An entry, live or in the trash; a hidden or missing one raises the same EntryNotFound."""
    found = Entry.objects.filter(pk=entry_id)
    entry = (visible(found, mode=mode) | in_trash(found, mode=mode)).first()
    if entry is None:
        raise EntryNotFound
    return entry


def get_trashed_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    """A trashed entry; a live, hidden or missing one raises the same EntryNotFound."""
    entries = in_trash(Entry.objects.filter(pk=entry_id), mode=mode)
    entry = _with_entry_fields(entries).first()
    if entry is None:
        raise EntryNotFound
    return entry
