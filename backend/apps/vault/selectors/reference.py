"""Countries, languages and currencies (docs/modules/vault.md → Slice 8)."""

from __future__ import annotations

from enum import StrEnum
from uuid import UUID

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


def list_reference(kind: ReferenceList, *, mode: PrivacyMode) -> list[ReferenceItem]:
    """Every row of one list: "thường dùng" first, then Vietnamese alphabet order.

    The rows are public standards, the same in both modes. `mode` is taken like in every
    selector, so owner-added rows (Phase 6, owner data) can be filtered here later
    without changing a caller.
    """
    rows = REFERENCE_MODELS[kind]._default_manager.all()
    return sorted(rows, key=lambda row: (not row.common, vietnamese_sort_key(row.name_vi)))


def get_reference(kind: ReferenceList, item_id: UUID, *, mode: PrivacyMode) -> ReferenceItem:
    item = REFERENCE_MODELS[kind]._default_manager.filter(pk=item_id).first()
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
    cache: ReferenceCache | None = None,
) -> ReferenceItem | None:
    """Look up a name or code, optionally sharing the index within one preview."""
    if cache is None:
        cache = {}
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
    """No row with this id in that list."""
