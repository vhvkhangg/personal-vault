"""Countries, languages and currencies (docs/modules/vault.md → Slice 8)."""

from __future__ import annotations

import unicodedata
from uuid import UUID

from django.db import transaction

from apps.vault import reference_loader
from apps.vault.models import REFERENCE_NAME_MAX_LENGTH, ReferenceItem
from apps.vault.selectors import REFERENCE_MODELS, ReferenceList, VaultError, get_reference
from apps.vault.services.core import normalized_if_valid
from apps.vault.services.outbox import save_record
from shared.privacy import PrivacyMode

# Ids resolve through the mode-aware selector, like every service, so owner-added rows
# (Phase 6, owner data) are covered without changing a caller.


class InvalidReferenceName(VaultError, ValueError):
    """A name needs a letter or digit and at most 100 characters."""

    public_message = "A name needs a letter or digit and at most 100 characters."


def clean_reference_name(text: str) -> str:
    """The name as stored; raises if invalid (admin forms use this too)."""
    cleaned = " ".join(unicodedata.normalize("NFC", text).split())
    if normalized_if_valid(cleaned, max_length=REFERENCE_NAME_MAX_LENGTH) is None:
        raise InvalidReferenceName
    return cleaned


@transaction.atomic
def load_reference_data() -> None:
    """Insert the rows of `reference_data.json` that are missing; never changes a row."""
    models = {kind.value: model for kind, model in REFERENCE_MODELS.items()}
    reference_loader.insert_missing(models, reference_loader.read_rows())


@transaction.atomic
def rename_reference(
    kind: ReferenceList, item_id: UUID, *, mode: PrivacyMode, name_vi: str, name_en: str
) -> ReferenceItem:
    item = get_reference(kind, item_id, mode=mode)
    names = clean_reference_name(name_vi), clean_reference_name(name_en)
    if (item.name_vi, item.name_en) == names:  # nothing to change: no write, no sync churn
        return item
    item.name_vi, item.name_en = names
    save_record(item, fields=["name_vi", "name_en"])
    return item


@transaction.atomic
def set_reference_common(
    kind: ReferenceList, item_id: UUID, *, mode: PrivacyMode, common: bool
) -> ReferenceItem:
    item = get_reference(kind, item_id, mode=mode)
    if item.common == common:  # nothing to change: no write, no sync churn
        return item
    item.common = common
    save_record(item, fields=["common"])
    return item
