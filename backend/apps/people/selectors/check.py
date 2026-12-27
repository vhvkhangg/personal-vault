"""The quick check (docs/modules/people.md → Slice 4): is the account behind a pasted
link, @handle, id or name already here? Hidden accounts answer only the fixed flags."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from uuid import UUID

from apps.people import links
from apps.people.models import Account
from apps.people.selectors.accounts import (
    ACCOUNT_DECIDED_ON,
    ACCOUNT_STATUS,
    get_platform,
    list_accounts,
)
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode

CHECK_LIMIT = 10


class MatchedBy(StrEnum):
    LINK = "link"
    HANDLE = "handle"
    ID = "id"
    NAME = "name"
    SIMILAR_NAME = "similar name"


EXACT_READINGS = frozenset({MatchedBy.LINK, MatchedBy.HANDLE, MatchedBy.ID, MatchedBy.NAME})


@dataclass(frozen=True)
class AccountMatch:
    account_id: UUID
    name: str
    platform: str
    handle: str
    matched_by: MatchedBy
    in_trash: bool  # the owner may restore it instead of adding it again
    status: str | None  # the current follow decision (None in the trash)
    decided_on: date | None


@dataclass(frozen=True)
class Prefill:
    """What the "Thêm" form starts with: only what the owner pasted (or chose)."""

    platform_id: UUID | None
    handle: str | None
    external_id: str | None
    url: str | None
    name: str | None


@dataclass(frozen=True)
class CheckResult:
    matches: list[AccountMatch]
    # PUBLIC mode only: an exact or a similar match exists, but only among hidden entries.
    nsfw_exact: bool
    nsfw_similar: bool
    prefill: Prefill | None

    @property
    def message(self) -> str | None:
        if self.nsfw_exact:
            return vault.NSFW_EXACT_MESSAGE
        if self.nsfw_similar:
            return vault.NSFW_SIMILAR_MESSAGE
        return None


def _folded(text: str) -> str:
    return unicodedata.normalize("NFC", text).casefold()


def _seen(account_ids: Sequence[UUID], *, mode: PrivacyMode) -> set[UUID]:
    """The accounts this mode may see, live or in the trash."""
    accounts = Account.objects.filter(pk__in=account_ids)
    live = vault.visible(accounts, mode=mode).values_list("pk", flat=True)
    trashed = vault.in_trash(accounts, mode=mode).values_list("pk", flat=True)
    return {*live, *trashed}


def _matches(hits: dict[UUID, MatchedBy], *, mode: PrivacyMode) -> list[AccountMatch]:
    """Visible accounts of `hits`, exact readings first, then newest first; at most 10."""
    live = {a.pk: a for a in list_accounts(mode=mode).filter(pk__in=list(hits))}
    trashed_ids = [pk for pk in hits if pk not in live]
    trashed = {e.pk: e for e in vault.list_trash(mode=mode).filter(pk__in=trashed_ids)}
    trashed_accounts = {
        a.pk: a
        for a in vault.in_trash(
            Account.objects.select_related("platform").filter(pk__in=list(trashed)), mode=mode
        )
    }
    found = []
    for pk, how in hits.items():
        row = live.get(pk) or trashed.get(pk)
        account = live.get(pk) or trashed_accounts.get(pk)
        if row is None or account is None:  # hidden: only the fixed flags tell about it
            continue
        found.append(
            AccountMatch(
                account_id=pk,
                name=getattr(row, vault.PRIMARY_NAME, None) or "",
                platform=account.platform.name,
                handle=account.handle,
                matched_by=how,
                in_trash=pk not in live,
                status=getattr(row, ACCOUNT_STATUS, None),
                decided_on=getattr(row, ACCOUNT_DECIDED_ON, None),
            )
        )
    found.sort(key=lambda m: str(m.account_id), reverse=True)  # newest first (UUIDv7)
    found.sort(key=lambda m: m.matched_by not in EXACT_READINGS)
    return found[:CHECK_LIMIT]


def check_account(text: str, *, mode: PrivacyMode, platform_id: UUID | None = None) -> CheckResult:
    """Is the account behind a pasted link, @handle, id or name already here, and what
    was decided? Hidden accounts answer only the two fixed flags (privacy.md → Dedup),
    the prefill comes only when nothing matches exactly."""
    reading = links.read(text)
    if platform_id is not None:
        get_platform(platform_id, mode=mode)  # an unknown one is not found
    platform = platform_id or reading.platform_id
    hits: dict[UUID, MatchedBy] = {}  # account id -> the first reading that matched it
    hidden_exact = False

    def consider(account_ids: Sequence[UUID], how: MatchedBy) -> None:
        nonlocal hidden_exact
        seen = _seen(account_ids, mode=mode)
        for pk in account_ids:
            if pk in seen:
                hits.setdefault(pk, how)
            else:
                hidden_exact = True

    if reading.link is not None:
        stored = Account.objects.exclude(url="").values_list("pk", "url", "platform_id")
        matched = [
            (pk, acc_platform_id)
            for pk, url, acc_platform_id in stored
            if links.clean_link(url) == reading.link
        ]
        seen = _seen([pk for pk, _ in matched], mode=mode)
        for pk, acc_platform_id in matched:
            if pk in seen:
                hits.setdefault(pk, MatchedBy.LINK)
            elif platform_id is None or acc_platform_id == platform_id:
                hidden_exact = True
    scope = (
        Account.objects.all() if platform is None else Account.objects.filter(platform_id=platform)
    )
    if reading.handle is not None:
        target = _folded(reading.handle)
        stored_handles = scope.exclude(handle="").values_list("pk", "handle")
        consider(
            [pk for pk, handle in stored_handles if handle and _folded(handle) == target],
            MatchedBy.HANDLE,
        )
    if reading.external_id is not None:
        target = _folded(reading.external_id)
        stored_ids = (
            scope.exclude(external_id__isnull=True)
            .exclude(external_id="")
            .values_list("pk", "external_id")
        )
        consider(
            [pk for pk, ext_id in stored_ids if ext_id and _folded(ext_id) == target],
            MatchedBy.ID,
        )
    nsfw_similar = False
    if reading.name is not None:
        names = vault.find_duplicates(
            reading.name, mode=mode, kind=Account.entry_kind(), hidden_among=scope
        )
        for match in names.exact:
            hits.setdefault(match.entry_id, MatchedBy.NAME)
        for match in names.similar:
            hits.setdefault(match.entry_id, MatchedBy.SIMILAR_NAME)
        hidden_exact = hidden_exact or names.nsfw_exact
        nsfw_similar = names.nsfw_similar
    matches = _matches(hits, mode=mode)
    exact_visible = any(m.matched_by in EXACT_READINGS for m in matches)
    # Like dedup: the flag only when the exact matches are hidden ones alone, so it never
    # tells about a hidden account beside a visible one, nor which reading found it.
    nsfw_exact = mode is not PrivacyMode.PRIVATE and hidden_exact and not exact_visible
    nsfw_similar = mode is not PrivacyMode.PRIVATE and nsfw_similar
    nothing_read = reading.link is None and reading.handle is None and reading.name is None
    # No "Thêm" when an exact match exists, visible or hidden (the fixed text already says
    # so: leaving the form out tells nothing more), or when nothing could be read.
    prefill = None
    if not (exact_visible or nsfw_exact or nothing_read):
        # An id from a known-platform link, or a plain digit token, fills the id field.
        as_id = (
            reading.external_id is not None
            if reading.link is not None
            else links.looks_like_id(reading.external_id)
        )
        prefill = Prefill(
            platform_id=platform,
            handle=None if as_id else reading.handle,
            external_id=reading.external_id if as_id else None,
            url=reading.url,
            name=reading.name or reading.handle,
        )
    return CheckResult(
        matches=matches,
        nsfw_exact=nsfw_exact,
        nsfw_similar=nsfw_similar,
        prefill=prefill,
    )
