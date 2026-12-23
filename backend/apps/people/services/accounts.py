"""Writes for accounts and platforms (docs/modules/people.md → Slice 2).

An account is created and named through `vault.create_named_entry` and updated through
`vault.save_with_stamp`. Its identity (handle, platform id, link) is checked
here; one account per (platform, id).
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator, Mapping, Sequence
from contextlib import contextmanager
from dataclasses import dataclass
from datetime import datetime
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.people import links, selectors
from apps.people.models import (
    ACCOUNT_EXISTS_MESSAGE,
    EXTERNAL_ID_MAX_LENGTH,
    HANDLE_MAX_LENGTH,
    PLATFORM_NAME_MAX_LENGTH,
    URL_MAX_LENGTH,
    Account,
    Platform,
)
from apps.people.services.decisions import DecisionData, check_decision, record_decision
from apps.vault import services as vault
from apps.vault.selectors import NSFW_EXACT_MESSAGE, VaultError
from shared.privacy import PrivacyMode

ACCOUNT_FIELDS = frozenset({"platform", "handle", "external_id", "url", "person", "note"})


class InvalidAccountValue(VaultError, ValueError):
    """An account needs a name and one of handle, id and link; texts within their size."""

    public_message = (
        "Tài khoản cần có tên và ít nhất một trong handle, ID, link (bắt đầu bằng http:// hoặc "
        "https://); handle và ID tối đa 100 ký tự, link tối đa 500."
    )


class AccountExists(VaultError):
    """This platform already has an account with this id (a visible one)."""

    public_message = ACCOUNT_EXISTS_MESSAGE


class HiddenAccountExists(VaultError):
    """The clash is with a hidden account: only the fixed dedup text (privacy.md)."""

    public_message = NSFW_EXACT_MESSAGE


class InvalidPlatformName(VaultError, ValueError):
    public_message = "Tên nền tảng cần có chữ hoặc số, tối đa 50 ký tự."


class DuplicatePlatformName(VaultError):
    public_message = "Đã có nền tảng tên này."


@dataclass(frozen=True)
class AccountIdentity:
    handle: str = ""
    external_id: str | None = None
    url: str = ""


def _text(value: object, *, max_length: int) -> str:
    if not isinstance(value, str):
        raise InvalidAccountValue
    cleaned = unicodedata.normalize("NFC", value).strip()
    if len(cleaned) > max_length:
        raise InvalidAccountValue
    return cleaned


def _account_values(changes: Mapping[str, object], *, mode: PrivacyMode) -> dict[str, Any]:
    """The checked model values for `changes`; ids resolved by mode (hidden: not found)."""
    values: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "platform":
            if not isinstance(value, UUID):
                raise InvalidAccountValue
            values[key] = selectors.get_platform(value, mode=mode)
        elif key == "person":
            if value is not None and not isinstance(value, UUID):
                raise InvalidAccountValue
            values["holder"] = None if value is None else selectors.get_person(value, mode=mode)
        elif key == "handle":
            values[key] = _text(value, max_length=HANDLE_MAX_LENGTH).lstrip("@").strip()
        elif key == "external_id":
            cleaned = "" if value is None else _text(value, max_length=EXTERNAL_ID_MAX_LENGTH)
            values[key] = cleaned or None
        elif key == "url":
            url = _text(value, max_length=URL_MAX_LENGTH)
            if url and not links.is_readable_link(url):  # http(s), and a host Python can read
                raise InvalidAccountValue
            values[key] = url
        elif key == "note":
            if not isinstance(value, str):
                raise InvalidAccountValue
            values[key] = unicodedata.normalize("NFC", value).strip()
        else:
            raise InvalidAccountValue
    return values


def _check_identity(*, handle: str, external_id: str | None, url: str) -> None:
    if not (handle or external_id or url):
        raise InvalidAccountValue


def check_identity(identity: AccountIdentity) -> AccountIdentity:
    """The identity as it would be stored, or `InvalidAccountValue`: the admin form shows
    the service's own rule as a form error."""
    values = _account_values(
        {"handle": identity.handle, "external_id": identity.external_id, "url": identity.url},
        mode=PrivacyMode.PRIVATE,  # no id is resolved for these three keys
    )
    _check_identity(**values)
    return AccountIdentity(**values)


def holder_changes(account_id: UUID, person_id: UUID | None, *, mode: PrivacyMode) -> bool:
    """Is this another holder than the one this mode sees (a hidden one reads as none)?
    Resending what is shown writes nothing and keeps a hidden link; without the PIN an NSFW
    holder stays (`vault.LinkedToNsfw`). The admin form asks this too."""
    account = selectors.get_account(account_id, mode=mode)
    if person_id == getattr(account, selectors.ACCOUNT_PERSON, None):
        return False
    vault.check_link_change(account.holder, mode=mode)
    return True


def refuse_clash(
    platform: Platform, external_id: str | None, *, mode: PrivacyMode, exclude: UUID | None
) -> None:
    """One account per (platform, id). A clash with a hidden account says only the fixed
    dedup text, never its id, name or anything else (privacy.md → Dedup). The admin form
    asks this too."""
    if external_id is None:
        return
    clashing = Account.objects.filter(platform=platform, external_id__iexact=external_id)
    if exclude is not None:
        clashing = clashing.exclude(pk=exclude)
    if not clashing.exists():
        return
    if selectors.any_seen(clashing, mode=mode):
        raise AccountExists
    raise HiddenAccountExists


@transaction.atomic
def create_account(
    *,
    mode: PrivacyMode,
    now: datetime,
    names: Sequence[vault.NewName],
    platform_id: UUID,
    identity: AccountIdentity,
    person_id: UUID | None = None,
    note: str = "",
    nsfw: bool = False,
    decision: DecisionData | None = None,
) -> Account:
    """Add an account, with its first follow decision when given (one step, one
    transaction: a bad decision saves nothing)."""
    # Before the person and the clash check: the refusal is the same whatever they are.
    vault.check_nsfw(Account.entry_kind(), mode=mode, nsfw=nsfw)
    if not names:
        raise InvalidAccountValue
    values = _account_values(
        {"platform": platform_id, "person": person_id, "handle": identity.handle,
         "external_id": identity.external_id, "url": identity.url, "note": note},
        mode=mode,
    )  # fmt: skip
    _check_identity(handle=values["handle"], external_id=values["external_id"], url=values["url"])
    if decision is not None:
        check_decision(decision, now=now)  # fail before anything is written
    refuse_clash(values["platform"], values["external_id"], mode=mode, exclude=None)
    try:
        with transaction.atomic():  # savepoint: two requests racing for the same id
            entry_id = vault.create_named_entry(
                Account,
                mode=mode,
                now=now,
                names=names,
                nsfw=nsfw,
                **values,
            )
    except IntegrityError:
        refuse_clash(values["platform"], values["external_id"], mode=mode, exclude=None)
        raise
    if decision is not None:
        # A fresh copy: the names above stamped the account, so this one carries its rev.
        record_decision(selectors.get_account(entry_id, mode=mode), decision, now=now)
    return selectors.get_account(entry_id, mode=mode)


@transaction.atomic
def update_account(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Account:
    """Change only the keys given; an empty change writes nothing. The NSFW mark has its
    own vault service, `set_nsfw`."""
    account = selectors.get_account(entry_id, mode=mode)
    if set(changes) - ACCOUNT_FIELDS:
        raise InvalidAccountValue
    values = _account_values(changes, mode=mode)
    if "holder" in values:
        wanted = values["holder"].pk if values["holder"] is not None else None
        if not holder_changes(account.pk, wanted, mode=mode):
            del values["holder"]
    changed = [key for key, value in values.items() if getattr(account, key) != value]
    if not changed:
        return account
    for key in changed:
        setattr(account, key, values[key])
    _check_identity(handle=account.handle, external_id=account.external_id, url=account.url)
    if {"platform", "external_id"} & set(changed):
        refuse_clash(account.platform, account.external_id, mode=mode, exclude=account.pk)
    try:
        with transaction.atomic():  # savepoint: two requests racing for the same id
            vault.save_with_stamp(account, now=now, fields=changed)
    except IntegrityError:
        refuse_clash(account.platform, account.external_id, mode=mode, exclude=account.pk)
        raise
    return selectors.get_account(account.pk, mode=mode)


# --- platforms ------------------------------------------------------------------------


def _platform_name(name: str) -> tuple[str, str]:
    cleaned = unicodedata.normalize("NFC", name).strip()
    normalized = vault.normalized_if_valid(cleaned, max_length=PLATFORM_NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidPlatformName
    return cleaned, normalized


def check_platform_name(name: str, *, exclude: UUID | None = None) -> str:
    """The cleaned name, or `InvalidPlatformName` / `DuplicatePlatformName`: the admin form
    shows the service's own rule as a form error."""
    cleaned, normalized = _platform_name(name)
    taken = Platform.objects.filter(normalized=normalized)
    if exclude is not None:
        taken = taken.exclude(pk=exclude)
    if taken.exists():
        raise DuplicatePlatformName
    return cleaned


@contextmanager
def _unique_platform_name() -> Iterator[None]:
    try:
        with transaction.atomic():  # savepoint: the unique normalised name
            yield
    except IntegrityError:
        raise DuplicatePlatformName from None


@transaction.atomic
def create_platform(*, name: str) -> Platform:
    cleaned, normalized = _platform_name(name)
    platform = Platform(name=cleaned, normalized=normalized)
    with _unique_platform_name():
        vault.insert_record(platform)
    return platform


@transaction.atomic
def rename_platform(platform_id: UUID, *, mode: PrivacyMode, name: str) -> Platform:
    platform = selectors.get_platform(platform_id, mode=mode)
    cleaned, normalized = _platform_name(name)
    if platform.name == cleaned:
        return platform  # nothing to change: no write, no sync churn
    platform.name, platform.normalized = cleaned, normalized
    with _unique_platform_name():
        vault.save_record(platform, fields=["name", "normalized"])
    return platform
