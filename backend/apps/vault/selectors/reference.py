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


def find_reference(kind: ReferenceList, text: str, *, mode: PrivacyMode) -> ReferenceItem | None:
    """Look up a name or code in the same reference list the owner can read."""
    key = " ".join(text.casefold().split())
    return next(
        (
            row
            for row in list_reference(kind, mode=mode)
            if key
            in {
                " ".join(value.casefold().split())
                for value in (row.name_vi, row.name_en, getattr(row, "code", ""))
            }
        ),
        None,
    )


class ReferenceNotFound(NotFoundError):
    """No row with this id in that list."""
