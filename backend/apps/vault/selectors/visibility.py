"""The visibility filter every reader starts from (docs/privacy.md → Where filtering
happens), and the entry lookups every service resolves ids through.

Every function takes the privacy mode keyword-only. Anything other than
`PrivacyMode.PRIVATE` is treated as PUBLIC.
"""

from __future__ import annotations

from collections.abc import Sequence
from uuid import UUID

from django.db.models import Model, OuterRef, QuerySet, Subquery

from apps.vault.models import Entry, EntryName
from apps.vault.sensitivity import public_entries, with_sensitivity
from shared.privacy import PrivacyMode


class VaultError(Exception):
    """Base of `vault`'s domain errors. `config/api.py` maps them to HTTP in one place.

    `public_message` is what the API answers: a fixed text per class, never a value of a
    record, so an error on a PRIVATE record says nothing about it (docs/privacy.md).
    """

    public_message = "Yêu cầu bị từ chối."


class NotFoundError(VaultError):
    """No such row visible in this mode: hidden and missing answer the same 404."""

    public_message = "Không tìm thấy."

    def __init__(self) -> None:
        super().__init__(self.public_message)


class EntryNotFound(NotFoundError):
    """No entry with this id is visible in this mode (missing and hidden look alike)."""


def _allowed[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Rows of `Entry` or a child model whose sensitivity this mode may see, live or not.

    Filters by entry id (child rows share their entry's id), so counts, pagination and
    aggregates on the result are filtered too.
    """
    if not issubclass(queryset.model, Entry):
        raise TypeError("visible()/in_trash() are for entries; use visible_children() for children")
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(pk__in=public_entries().values("pk"))


def visible[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Live entries (not in the trash) this mode may see: what every reader starts from."""
    return _allowed(queryset, mode=mode).filter(deleted_at__isnull=True)


def visible_entry_ids(*, mode: PrivacyMode) -> QuerySet[Entry, UUID]:
    return visible(Entry.objects.all(), mode=mode).order_by().values_list("pk", flat=True)


def in_trash[M: Model](queryset: QuerySet[M], *, mode: PrivacyMode) -> QuerySet[M]:
    """Entries in the trash this mode may see: the same sensitivity rule as `visible`."""
    return _allowed(queryset, mode=mode).filter(deleted_at__isnull=False)


def _allowed_children[M: Model](
    queryset: QuerySet[M], *, mode: PrivacyMode, owner: str
) -> QuerySet[M]:
    if mode is PrivacyMode.PRIVATE:
        return queryset
    return queryset.filter(**{f"{owner}__in": public_entries().values("pk")})


def visible_children[M: Model](
    queryset: QuerySet[M], *, mode: PrivacyMode, owner: str = "entry"
) -> QuerySet[M]:
    """Keep only child records (not entries themselves) whose owner entry is visible."""
    live = queryset.filter(**{f"{owner}__deleted_at__isnull": True})
    return _allowed_children(live, mode=mode, owner=owner)


def visible_links[M: Model](
    queryset: QuerySet[M], *, mode: PrivacyMode, ends: Sequence[str]
) -> QuerySet[M]:
    """Keep only rows that link entries (a relationship, a credit) whose every end is
    visible and live: a link to a hidden entry vanishes (docs/privacy.md → Derived data)."""
    if not ends:
        raise ValueError("a link rule needs at least one end")
    for end in ends:
        queryset = visible_children(queryset, mode=mode, owner=end)
    return queryset


PRIMARY_NAME = "pv_primary_name"  # annotation read by `schemas.EntryOut`


def _with_entry_fields[QS: QuerySet[Entry]](queryset: QS) -> QS:
    """Add what `schemas.EntryOut` reads (sensitivity flag, primary name) in one query.

    Callers pass an already filtered queryset; other apps use `entry_rows`, which filters.
    """
    primary = EntryName.objects.filter(entry=OuterRef("pk"), is_primary=True).values("text")
    return with_sensitivity(queryset).annotate(**{PRIMARY_NAME: Subquery(primary[:1])})


def entry_rows[M: Entry](
    queryset: QuerySet[M], *, mode: PrivacyMode, tag_ids: Sequence[UUID] = ()
) -> QuerySet[M]:
    """Live entries of `queryset` this mode may see, with the fields `EntryOut` reads;
    with `tag_ids`, only those having every tag (a hidden tag answers like an unknown one).

    The one way a module builds entry rows for a response: it cannot get the fields
    without the filter (a row without them shows as PRIVATE with no name, fail-closed).
    """
    from apps.vault.selectors.tags import _having_tags  # tags builds on this module

    return _with_entry_fields(_having_tags(visible(queryset, mode=mode), tag_ids, mode=mode))


def get_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    entry = entry_rows(Entry.objects.filter(pk=entry_id), mode=mode).first()
    if entry is None:
        raise EntryNotFound
    return entry
