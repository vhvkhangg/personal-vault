"""Entry names (docs/modules/vault.md → Slice 4)."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.vault import adapters
from apps.vault.models import NAME_MAX_LENGTH, EntryName, NameLanguage
from apps.vault.selectors import VaultError, get_entry, get_name
from apps.vault.services.core import ensure_still_visible, normalized_if_valid, save_with_stamp
from shared.privacy import PrivacyMode


@dataclass(frozen=True)
class NewName:
    text: str
    language: NameLanguage


class InvalidName(VaultError, ValueError):
    """A name must contain a letter or digit and be at most 500 characters."""

    public_message = "A name must contain a letter or digit and be at most 500 characters."


class LastNameRequired(VaultError):
    """An entry keeps at least one name: add another before removing this one."""

    public_message = "An entry keeps at least one name: add another before removing this one."


class DuplicateName(VaultError):
    """This entry already has that name (compared normalised)."""

    public_message = "This entry already has that name (compared normalised)."


def _make_primary(name: EntryName) -> None:
    # Clear the old primary first: the database allows one primary per entry.
    EntryName.objects.filter(entry_id=name.entry_id, is_primary=True).exclude(pk=name.pk).update(
        is_primary=False
    )
    EntryName.objects.filter(pk=name.pk).update(is_primary=True)
    name.is_primary = True


@transaction.atomic
def add_name(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    text: str,
    language: NameLanguage,
    primary: bool,
    now: datetime,
) -> EntryName:
    entry = get_entry(entry_id, mode=mode)
    cleaned = unicodedata.normalize("NFC", text).strip()
    normalized = normalized_if_valid(cleaned, max_length=NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidName
    first = not EntryName.objects.filter(entry=entry).exists()
    try:
        with transaction.atomic():  # savepoint: a parallel add of the same name
            name = EntryName.objects.create(
                entry=entry, text=cleaned, language=language, normalized=normalized
            )
    except IntegrityError:
        raise DuplicateName from None
    if primary or first:
        _make_primary(name)
    adapters.index_name(name.pk.hex, normalized)
    save_with_stamp(entry, now=now, fields=[])
    ensure_still_visible(entry.pk, mode=mode)
    return name


@transaction.atomic
def add_names(
    entry_id: UUID, names: Sequence[NewName], *, mode: PrivacyMode, now: datetime
) -> None:
    """Add the names in order, making the first one primary."""
    for position, name in enumerate(names):
        add_name(
            entry_id, mode=mode, text=name.text, language=name.language, primary=position == 0,
            now=now,
        )  # fmt: skip


@transaction.atomic
def remove_name(name_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    name = get_name(name_id, mode=mode)
    entry = name.entry
    if not EntryName.objects.filter(entry=entry).exclude(pk=name.pk).exists():
        raise LastNameRequired
    name.delete()  # a database trigger removes its search-index rows
    if name.is_primary:
        successor = EntryName.objects.filter(entry=entry).order_by("id").first()
        if successor is not None:
            _make_primary(successor)
    save_with_stamp(entry, now=now, fields=[])
    ensure_still_visible(entry.pk, mode=mode)


@transaction.atomic
def set_primary_name(name_id: UUID, *, mode: PrivacyMode, now: datetime) -> EntryName:
    name = get_name(name_id, mode=mode)
    if not name.is_primary:  # no write (and no sync churn) when nothing changes
        _make_primary(name)
        save_with_stamp(name.entry, now=now, fields=[])
        ensure_still_visible(name.entry_id, mode=mode)
    return name
