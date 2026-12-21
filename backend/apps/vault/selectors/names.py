"""Entry names and dedup (docs/modules/vault.md → Slice 4)."""

from __future__ import annotations

from collections.abc import Collection
from dataclasses import dataclass, field
from uuid import UUID

from django.db.models import QuerySet

from apps.vault import adapters
from apps.vault.models import Entry, EntryName
from apps.vault.selectors.visibility import (
    EntryNotFound,
    _allowed_children,
    get_entry,
    visible,
    visible_children,
)
from shared.privacy import PrivacyMode
from shared.text import has_cjk, normalize_name

PRIVATE_EXACT_MESSAGE = "Đã có trong mục riêng tư"
PRIVATE_SIMILAR_MESSAGE = "Có thể trùng với một mục riêng tư"
MAX_SIMILAR = 5


@dataclass(frozen=True)
class NameMatch:
    entry_id: UUID
    kind: str
    name: str
    language: str
    in_trash: bool  # the owner may restore it instead of entering it again


@dataclass(frozen=True)
class Duplicates:
    exact: list[NameMatch] = field(default_factory=list)
    similar: list[NameMatch] = field(default_factory=list)
    # PUBLIC mode only: a match exists among hidden entries, with no visible match.
    private_exact: bool = False
    private_similar: bool = False

    @property
    def message(self) -> str | None:
        if self.private_exact:
            return PRIVATE_EXACT_MESSAGE
        if self.private_similar:
            return PRIVATE_SIMILAR_MESSAGE
        return None


def _match(name: EntryName) -> NameMatch:
    entry = name.entry
    return NameMatch(
        name.entry_id, entry.kind, name.text, name.language, entry.deleted_at is not None
    )


def _rank_key(query: str, name: EntryName) -> tuple[int, int, str]:
    """Score from the query and the name alone, never from other rows, so PRIVATE names
    cannot change which visible names are shown or their order."""
    if has_cjk(query):
        closeness = 0 if query in name.normalized else 1
    else:
        closeness = -len(set(query.split()) & set(name.normalized.split()))
    return closeness, abs(len(name.normalized) - len(query)), name.id.hex


def _dedup_scope(names: QuerySet[EntryName], *, mode: PrivacyMode) -> QuerySet[EntryName]:
    # Dedup reads live and trashed entries alike (owner, slice 6), with the same
    # sensitivity rule; only sensitivity, never the trash, makes a match "hidden".
    return _allowed_children(names, mode=mode, owner="entry")


def _has_hidden(names: QuerySet[EntryName], *, mode: PrivacyMode) -> bool:
    return names.exclude(pk__in=_dedup_scope(names, mode=mode).values("pk")).exists()


def find_duplicates(
    text: str, *, mode: PrivacyMode, kind: str | None, hidden_among: QuerySet[Entry] | None = None
) -> Duplicates:
    """Exact and similar names, limited to `kind` when given, filtered by `mode`.

    Candidates are filtered by visibility before they are ranked or cut, and ranking uses
    no statistics of other rows. In PUBLIC mode a match that exists only among hidden
    entries is a bare flag (docs/privacy.md → Dedup). `hidden_among` scopes the flags;
    by default they cover every kind.
    """
    query = normalize_name(text)
    if not query:
        return Duplicates()
    every_kind = EntryName.objects.select_related("entry")
    scoped = every_kind.filter(entry__kind=kind) if kind is not None else every_kind

    flag_names = every_kind
    if hidden_among is not None:
        flag_names = flag_names.filter(entry_id__in=hidden_among.values("pk"))
    exact_for_flag = flag_names.filter(normalized=query)
    exact = list(_dedup_scope(scoped.filter(normalized=query), mode=mode).order_by("id"))

    found = adapters.substring_match(query) if has_cjk(query) else adapters.words_match(query)
    # An entry matched exactly is never a similar match, in the lists or in the flag.
    similar_for_flag = flag_names.filter(id__in=found).exclude(
        entry__in=exact_for_flag.values("entry")
    )
    candidates = _dedup_scope(scoped.filter(id__in=found).exclude(normalized=query), mode=mode)
    # One line per entry, best name first, and never an entry already matched exactly.
    seen = {name.entry_id for name in exact}
    similar: list[EntryName] = []
    for name in sorted(candidates, key=lambda name: _rank_key(query, name)):
        if name.entry_id not in seen and len(similar) < MAX_SIMILAR:
            seen.add(name.entry_id)
            similar.append(name)

    return Duplicates(
        exact=[_match(name) for name in exact],
        similar=[_match(name) for name in similar],
        private_exact=not exact and _has_hidden(exact_for_flag, mode=mode),
        private_similar=not similar and _has_hidden(similar_for_flag, mode=mode),
    )


def list_names(entry_id: UUID, *, mode: PrivacyMode) -> QuerySet[EntryName]:
    entry = get_entry(entry_id, mode=mode)
    return visible_children(EntryName.objects.filter(entry=entry), mode=mode).order_by(
        "-is_primary", "id"
    )


def find_live_entries(text: str, *, kind: str, mode: PrivacyMode) -> list[Entry]:
    """One result per live entry even if several of its names normalise alike."""
    names = EntryName.objects.filter(normalized=normalize_name(text))
    entries = Entry.objects.filter(kind=kind, pk__in=names.values("entry_id"))
    return list(visible(entries, mode=mode).order_by("pk"))


def dedup_primary_names(ids: Collection[UUID], *, mode: PrivacyMode) -> dict[UUID, str]:
    """Primary names for visible dedup matches, which may include the trash."""
    names = EntryName.objects.filter(entry_id__in=ids, is_primary=True)
    return dict(_dedup_scope(names, mode=mode).values_list("entry_id", "text"))


def other_names_by_entry(entries: QuerySet[Entry], *, mode: PrivacyMode) -> dict[UUID, list[str]]:
    """The names besides the primary one of each visible live entry in `entries`, oldest
    first, in one query (for lists that show every row, such as an export)."""
    names = EntryName.objects.filter(entry__in=entries.values("pk"), is_primary=False)
    found: dict[UUID, list[str]] = {}
    rows = visible_children(names, mode=mode).order_by("entry_id", "id")
    for entry_id, text in rows.values_list("entry_id", "text"):
        found.setdefault(entry_id, []).append(text)
    return found


def get_name(name_id: UUID, *, mode: PrivacyMode) -> EntryName:
    """A name whose entry is visible in `mode`; hidden and missing look alike."""
    name = visible_children(EntryName.objects.filter(pk=name_id), mode=mode).first()
    if name is None:
        raise EntryNotFound
    return name
