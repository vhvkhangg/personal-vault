"""Countries, languages and currencies (docs/modules/vault.md → Slice 8)."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

from django.db.models import QuerySet

from apps.vault.models import Country, Currency, Language, ReferenceItem
from apps.vault.selectors.visibility import NotFoundError
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key


class ReferenceList(StrEnum):
    COUNTRY = "countries"
    LANGUAGE = "languages"
    CURRENCY = "currencies"


type ReferenceCache = dict[tuple[PrivacyMode, ReferenceList], dict[str, ReferenceItem]]


REFERENCE_MODELS: dict[ReferenceList, type[ReferenceItem]] = {
    ReferenceList.COUNTRY: Country,
    ReferenceList.LANGUAGE: Language,
    ReferenceList.CURRENCY: Currency,
}


def _visible_rows(kind: ReferenceList, *, mode: PrivacyMode) -> QuerySet[ReferenceItem]:
    """The rows of one list this mode may see.

    The rows are public standards, the same in both modes. `mode` is taken like in every
    selector, so owner-added rows (Phase 6, owner data) can be filtered here later
    without changing a caller.
    """
    return REFERENCE_MODELS[kind]._default_manager.all()


def list_reference(kind: ReferenceList, *, mode: PrivacyMode) -> list[ReferenceItem]:
    """Every row of one list: "thường dùng" first, then Vietnamese alphabet order."""
    rows = _visible_rows(kind, mode=mode)
    return sorted(rows, key=lambda row: (not row.common, vietnamese_sort_key(row.name_vi)))


def get_reference(kind: ReferenceList, item_id: UUID, *, mode: PrivacyMode) -> ReferenceItem:
    item = _visible_rows(kind, mode=mode).filter(pk=item_id).first()
    if item is None:
        raise ReferenceNotFound
    return item


def get_reference_by_code(kind: ReferenceList, code: str, *, mode: PrivacyMode) -> ReferenceItem:
    """The one row with this code, exactly as the standard writes it ("VN", "VND")."""
    rows = _visible_rows(kind, mode=mode)
    # Every list has a unique code, but on its own model: `ReferenceItem` does not know it.
    item = rows.filter(code=code).first()  # type: ignore[misc]
    if item is None:
        raise ReferenceNotFound
    return item


def _reference_key(text: str) -> str:
    return " ".join(text.casefold().split())


def find_reference(
    kind: ReferenceList,
    text: str,
    *,
    mode: PrivacyMode,
    cache: ReferenceCache,
) -> ReferenceItem | None:
    """Look up a name or code with an index shared within one preview."""
    read_mode = PrivacyMode.PRIVATE if mode is PrivacyMode.PRIVATE else PrivacyMode.PUBLIC
    key = (read_mode, kind)
    if key not in cache:
        matches: dict[str, ReferenceItem] = {}
        for row in list_reference(kind, mode=read_mode):
            for value in (row.name_vi, row.name_en, getattr(row, "code", "")):
                # Preserve the precedence of the ordered list when two labels coincide.
                matches.setdefault(_reference_key(value), row)
        cache[key] = matches
    return cache[key].get(_reference_key(text))


class ReferenceNotFound(NotFoundError):
    """No row with this id or code in that list."""
