"""Writes for accounts and platforms (docs/modules/people.md → Slice 2).

An account is written through `vault.create_entry` / `save_with_stamp` and named through
`vault.add_name`, like every entry. Its identity (handle, platform id, link) is checked
here; one account per (platform, id). Platforms are managed in PRIVATE mode only.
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
    EXTERNAL_ID_MAX_LENGTH,
    HANDLE_MAX_LENGTH,
    PLATFORM_NAME_MAX_LENGTH,
    URL_MAX_LENGTH,
    Account,
    Platform,
)
from apps.people.services.decisions import DecisionData, check_decision, record_decision
from apps.vault import services as vault
from apps.vault.selectors import PRIVATE_EXACT_MESSAGE, VaultError
from shared.privacy import PrivacyMode, Sensitivity

ACCOUNT_FIELDS = frozenset({"platform", "handle", "external_id", "url", "person", "note"})


class InvalidAccountValue(VaultError, ValueError):
    """An account needs a name and one of handle, id and link; texts within their size."""

    public_message = (
        "An account needs a name and at least one of handle, id and link (http or https);"
        " handle and id up to 100 characters, link up to 500."
    )


class AccountExists(VaultError):
    """This platform already has an account with this id (a visible one)."""

    public_message = "This platform already has an account with this id."


class HiddenAccountExists(VaultError):
    """The clash is with a hidden account: only the fixed dedup text (privacy.md)."""

    public_message = PRIVATE_EXACT_MESSAGE


class PersonChangeNeedsPrivateMode(VaultError):
    """Who holds an account changes in PRIVATE mode only: PUBLIC mode cannot see a hidden
    person, so it could neither keep nor replace that link without telling."""

    public_message = "Unlock PRIVATE mode to change the person of an account."


class PlatformsNeedPrivateMode(VaultError):
    """Platforms are added and renamed in PRIVATE mode only (like tags)."""

    public_message = "Platforms are added and renamed in PRIVATE mode only."


class InvalidPlatformName(VaultError, ValueError):
    public_message = "A platform name needs a letter or digit and at most 50 characters."


class DuplicatePlatformName(VaultError):
    public_message = "There is already a platform with this name."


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


def _refuse_clash(
    platform: Platform, external_id: str | None, *, mode: PrivacyMode, exclude: UUID | None
) -> None:
    """One account per (platform, id). A clash with a hidden account says only the fixed
    dedup text, never its id, name or anything else (privacy.md → Dedup)."""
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
    sensitivity_override: Sensitivity | None = None,
    decision: DecisionData | None = None,
) -> Account:
    """Add an account, with its first follow decision when given (one step, one
    transaction: a bad decision saves nothing)."""
    if not names:
        raise InvalidAccountValue
    if mode is not PrivacyMode.PRIVATE and (nsfw or sensitivity_override == Sensitivity.PRIVATE):
        # Before the clash check, so PUBLIC mode never learns about a hidden account.
        raise vault.PrivateRecordNeedsPrivateMode
    vault.refuse_public_pin(mode=mode, current=None, new=sensitivity_override)
    values = _account_values(
        {"platform": platform_id, "person": person_id, "handle": identity.handle,
         "external_id": identity.external_id, "url": identity.url, "note": note},
        mode=mode,
    )  # fmt: skip
    _check_identity(handle=values["handle"], external_id=values["external_id"], url=values["url"])
    if decision is not None:
        check_decision(decision, now=now)  # fail before anything is written
    _refuse_clash(values["platform"], values["external_id"], mode=mode, exclude=None)
    try:
        with transaction.atomic():  # savepoint: two requests racing for the same id
            account = vault.create_entry(
                Account, now=now, nsfw=nsfw, sensitivity_override=sensitivity_override, **values
            )
    except IntegrityError:
        _refuse_clash(values["platform"], values["external_id"], mode=mode, exclude=None)
        raise
    vault.ensure_still_visible(account.pk, mode=mode)
    for position, name in enumerate(names):
        vault.add_name(
            account.pk, mode=mode, text=name.text, language=name.language,
            primary=position == 0, now=now,
        )  # fmt: skip
    if decision is not None:
        # A fresh copy: the names above stamped the account, so this one carries its rev.
        record_decision(selectors.get_account(account.pk, mode=mode), decision, mode=mode, now=now)
    return selectors.get_account(account.pk, mode=mode)


@transaction.atomic
def update_account(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Account:
    """Change only the keys given; an empty change writes nothing. Sensitivity has its
    own vault service, `set_sensitivity`."""
    account = selectors.get_account(entry_id, mode=mode)
    if set(changes) - ACCOUNT_FIELDS:
        raise InvalidAccountValue
    values = _account_values(changes, mode=mode)
    if "holder" in values:
        # Compare with the person this mode sees (a hidden one reads as none), never the
        # stored link: resending what is shown writes nothing and keeps a hidden link.
        shown = getattr(account, selectors.ACCOUNT_PERSON, None)
        wanted = values["holder"].pk if values["holder"] is not None else None
        if wanted == shown:
            del values["holder"]
        elif mode is not PrivacyMode.PRIVATE:
            raise PersonChangeNeedsPrivateMode
    changed = [key for key, value in values.items() if getattr(account, key) != value]
    if not changed:
        return account
    for key in changed:
        setattr(account, key, values[key])
    _check_identity(handle=account.handle, external_id=account.external_id, url=account.url)
    if {"platform", "external_id"} & set(changed):
        _refuse_clash(account.platform, account.external_id, mode=mode, exclude=account.pk)
    try:
        with transaction.atomic():  # savepoint: two requests racing for the same id
            vault.save_with_stamp(account, now=now, fields=changed)
    except IntegrityError:
        _refuse_clash(account.platform, account.external_id, mode=mode, exclude=account.pk)
        raise
    vault.ensure_still_visible(account.pk, mode=mode)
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


def _require_private(mode: PrivacyMode) -> None:
    if mode is not PrivacyMode.PRIVATE:
        raise PlatformsNeedPrivateMode


@contextmanager
def _unique_platform_name() -> Iterator[None]:
    try:
        with transaction.atomic():  # savepoint: the unique normalised name
            yield
    except IntegrityError:
        raise DuplicatePlatformName from None


@transaction.atomic
def create_platform(*, mode: PrivacyMode, name: str) -> Platform:
    _require_private(mode)
    cleaned, normalized = _platform_name(name)
    platform = Platform(name=cleaned, normalized=normalized)
    with _unique_platform_name():
        vault.insert_record(platform)
    return platform


@transaction.atomic
def rename_platform(platform_id: UUID, *, mode: PrivacyMode, name: str) -> Platform:
    _require_private(mode)
    platform = selectors.get_platform(platform_id, mode=mode)
    cleaned, normalized = _platform_name(name)
    if platform.name == cleaned:
        return platform  # nothing to change: no write, no sync churn
    platform.name, platform.normalized = cleaned, normalized
    with _unique_platform_name():
        vault.save_record(platform, fields=["name", "normalized"])
    return platform
