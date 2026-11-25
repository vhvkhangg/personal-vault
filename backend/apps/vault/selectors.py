"""Reads for `vault`, and the visibility filter every module's selectors start from.

Every function takes the privacy mode keyword-only (docs/privacy.md → Where filtering
happens). Anything other than `PrivacyMode.PRIVATE` is treated as PUBLIC.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from uuid import UUID

from django.db.models import Model, OuterRef, QuerySet, Subquery

from apps.vault import adapters
from apps.vault.models import Entry, EntryName
from apps.vault.sensitivity import public_entries, with_sensitivity
from shared.privacy import PrivacyMode
from shared.text import has_cjk, normalize_name


class VaultError(Exception):
    """Base of `vault`'s domain errors."""


class EntryNotFound(VaultError):
    """No entry with this id is visible in this mode (missing and hidden look alike)."""

    def __init__(self) -> None:
        super().__init__("Entry not found.")


def visible[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Keep only rows of `Entry` or of a child model that this mode may see.

    Filters by entry id (child rows share their entry's id), so counts, pagination and
    aggregates on the result are filtered too.
    """
    if not issubclass(queryset.model, Entry):
        raise TypeError("visible() is for entries; use visible_children() for child records")
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(pk__in=public_entries().values("pk"))


def visible_children[M: Model](
    queryset: QuerySet[M], *, mode: PrivacyMode, owner: str = "entry"
) -> QuerySet[M]:
    """Keep only child records (not entries themselves) whose owner entry is visible."""
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(**{f"{owner}__in": public_entries().values("pk")})


PRIMARY_NAME = "pv_primary_name"  # annotation read by `schemas.EntryOut`


def _with_primary_name(queryset: QuerySet[Entry]) -> QuerySet[Entry]:
    primary = EntryName.objects.filter(entry=OuterRef("pk"), is_primary=True).values("text")
    return queryset.annotate(**{PRIMARY_NAME: Subquery(primary[:1])})


def list_entries(*, mode: PrivacyMode) -> QuerySet[Entry]:
    entries = visible(Entry.objects.order_by("-created_at", "-id"), mode=mode)
    return _with_primary_name(with_sensitivity(entries))


def get_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    entries = visible(Entry.objects.filter(pk=entry_id), mode=mode)
    entry = _with_primary_name(with_sensitivity(entries)).first()
    if entry is None:
        raise EntryNotFound
    return entry


# --- names and dedup (docs/modules/vault.md → Slice 4) -------------------------------

PRIVATE_EXACT_MESSAGE = "Đã có trong mục riêng tư"
PRIVATE_SIMILAR_MESSAGE = "Có thể trùng với một mục riêng tư"
MAX_SIMILAR = 5
# How many candidates to read from the index before filtering by kind and visibility.
CANDIDATE_LIMIT = 200


@dataclass(frozen=True)
class NameMatch:
    entry_id: UUID
    kind: str
    name: str
    language: str


@dataclass(frozen=True)
class Duplicates:
    exact: list[NameMatch] = field(default_factory=list)
    similar: list[NameMatch] = field(default_factory=list)
    # PUBLIC mode only: a match exists, but only among entries this mode cannot see.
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
    return NameMatch(name.entry_id, name.entry.kind, name.text, name.language)


def _similar_ids(normalized: str) -> list[str]:
    if has_cjk(normalized):
        return adapters.match_substring(normalized, limit=CANDIDATE_LIMIT)
    return adapters.match_words(normalized, limit=CANDIDATE_LIMIT)


def find_duplicates(text: str, *, mode: PrivacyMode, kind: str | None) -> Duplicates:
    """Exact and similar names, limited to `kind` when given, filtered by `mode`.

    In PUBLIC mode a match that exists only among hidden entries is reported as a bare
    flag: no id, name, kind or count (docs/privacy.md → Dedup).
    """
    normalized = normalize_name(text)
    if not normalized:
        return Duplicates()
    names = EntryName.objects.select_related("entry")
    if kind is not None:
        names = names.filter(entry__kind=kind)

    exact_all = names.filter(normalized=normalized)
    exact = list(visible_children(exact_all, mode=mode).order_by("entry_id", "id"))

    ranked_ids = _similar_ids(normalized)
    similar_all = names.filter(id__in=ranked_ids).exclude(normalized=normalized)
    visible_similar = {str(name.id): name for name in visible_children(similar_all, mode=mode)}
    similar = [visible_similar[i] for i in ranked_ids if i in visible_similar][:MAX_SIMILAR]

    return Duplicates(
        exact=[_match(name) for name in exact],
        similar=[_match(name) for name in similar],
        private_exact=not exact and exact_all.exists(),
        private_similar=not similar and similar_all.exists(),
    )


def list_names(entry_id: UUID, *, mode: PrivacyMode) -> QuerySet[EntryName]:
    entry = get_entry(entry_id, mode=mode)
    return EntryName.objects.filter(entry=entry).order_by("-is_primary", "id")


def get_name(name_id: UUID, *, mode: PrivacyMode) -> EntryName:
    """A name whose entry is visible in `mode`; hidden and missing look alike."""
    name = visible_children(EntryName.objects.filter(pk=name_id), mode=mode).first()
    if name is None:
        raise EntryNotFound
    return name
