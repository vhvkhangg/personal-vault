"""Entry names (docs/modules/vault.md → Slice 4)."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.vault import adapters
from apps.vault.models import (
    DUPLICATE_NAME_MESSAGE,
    NAME_MAX_LENGTH,
    Entry,
    EntryName,
    NameLanguage,
)
from apps.vault.selectors import VaultError, get_entry, get_name, list_names
from apps.vault.services.core import (
    create_entry,
    ensure_still_visible,
    normalized_if_valid,
    refuse_public_pin,
    save_with_stamp,
)
from shared.privacy import PrivacyMode, Sensitivity


@dataclass(frozen=True)
class NewName:
    text: str
    language: NameLanguage


class InvalidName(VaultError, ValueError):
    """A name must contain a letter or digit and be at most 500 characters."""

    public_message = "Tên cần có chữ hoặc số, tối đa 500 ký tự."


class LastNameRequired(VaultError):
    """An entry keeps at least one name: add another before removing this one."""

    public_message = "Mục cần giữ ít nhất một tên: thêm tên khác trước khi xóa tên này."


class DuplicateName(VaultError):
    """This entry already has that name (compared normalised)."""

    public_message = DUPLICATE_NAME_MESSAGE


def _make_primary(name: EntryName) -> None:
    # Clear the old primary first: the database allows one primary per entry.
    EntryName.objects.filter(entry_id=name.entry_id, is_primary=True).exclude(pk=name.pk).update(
        is_primary=False
    )
    EntryName.objects.filter(pk=name.pk).update(is_primary=True)
    name.is_primary = True


def _checked_name(text: str) -> tuple[str, str]:
    cleaned = unicodedata.normalize("NFC", text).strip()
    normalized = normalized_if_valid(cleaned, max_length=NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidName
    return cleaned, normalized


def _insert_name(entry: Entry, text: str, normalized: str, language: str) -> EntryName:
    try:
        with transaction.atomic():  # savepoint: a parallel add of the same name
            name = EntryName.objects.create(
                entry=entry, text=text, language=language, normalized=normalized
            )
    except IntegrityError:
        raise DuplicateName from None
    adapters.index_name(name.pk.hex, normalized)
    return name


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
    cleaned, normalized = _checked_name(text)
    first = not EntryName.objects.filter(entry=entry).exists()
    name = _insert_name(entry, cleaned, normalized, language)
    if primary or first:
        _make_primary(name)
    save_with_stamp(entry, now=now, fields=[])
    ensure_still_visible(entry.pk, mode=mode)
    return name


@transaction.atomic
def rename_entry(entry_id: UUID, *, mode: PrivacyMode, now: datetime, text: str) -> EntryName:
    """Replace the primary name, promoting an existing alias when it matches."""
    entry = get_entry(entry_id, mode=mode)
    cleaned, normalized = _checked_name(text)
    names = list_names(entry_id, mode=mode)
    primary = names.filter(is_primary=True).first()
    if primary is not None and primary.text == cleaned:
        return primary

    name = names.filter(normalized=normalized).first()
    if name is None:
        language = primary.language if primary is not None else NameLanguage.VI
        name = _insert_name(entry, cleaned, normalized, language)
    elif name.text != cleaned:
        name.text = cleaned
        name.save(update_fields=["text"])

    if not name.is_primary:
        _make_primary(name)
        if primary is not None:
            primary.delete()  # the deletion trigger drops the old name's index rows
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
def create_named_entry(
    model: type[Entry], *, mode: PrivacyMode, now: datetime, names: Sequence[NewName],
    nsfw: bool = False, sensitivity_override: Sensitivity | None = None,
    **fields: object,
) -> UUID:  # fmt: skip
    """Create a visible named entry and its outbox changes as one transaction."""
    if not names:
        raise InvalidName
    refuse_public_pin(mode=mode, current=None, new=sensitivity_override)
    entry = create_entry(
        model, now=now, nsfw=nsfw, sensitivity_override=sensitivity_override, **fields
    )
    ensure_still_visible(entry.pk, mode=mode)
    add_names(entry.pk, names, mode=mode, now=now)
    return entry.pk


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
