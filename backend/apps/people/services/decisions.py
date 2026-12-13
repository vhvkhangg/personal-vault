"""Writes for the follow decision log (docs/modules/people.md → Slice 3).

A decision is a child record of its account: the account resolves by mode (a hidden or
trashed one is "not found"), and each write stamps the account, so sync sees its
history change.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.people import selectors
from apps.people.models import FOLLOW_TEXT_MAX_LENGTH, Account, FollowDecision, FollowStatus
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode

DECISION_FIELDS = frozenset({"status", "decided_on", "reason", "seen_at"})


class InvalidDecision(VaultError, ValueError):
    """A known decision, a date not after today, reason and place up to 500 characters."""

    public_message = (
        "Quyết định follow cần trạng thái trong danh sách và ngày không sau hôm nay; lý do và "
        "nơi thấy tối đa 500 ký tự."
    )


@dataclass(frozen=True)
class DecisionData:
    """A new decision; `decided_on` None means today (Vietnam time)."""

    status: FollowStatus
    decided_on: date | None = None
    reason: str = ""
    seen_at: str = ""


def _text(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidDecision
    cleaned = unicodedata.normalize("NFC", value).strip()
    if len(cleaned) > FOLLOW_TEXT_MAX_LENGTH:
        raise InvalidDecision
    return cleaned


def _values(changes: Mapping[str, object], *, now: datetime) -> dict[str, Any]:
    if set(changes) - DECISION_FIELDS:
        raise InvalidDecision
    values: dict[str, Any] = {}
    for key, value in changes.items():
        if key == "status":
            if value not in FollowStatus.values:
                raise InvalidDecision
            values[key] = value
        elif key == "decided_on":
            # A datetime is a date too; only a plain day, and never after the owner's today.
            if type(value) is not date or value > timezone.localdate(now):
                raise InvalidDecision
            values[key] = value
        else:
            values[key] = _text(value)
    return values


def _new_values(decision: DecisionData, *, now: datetime) -> dict[str, Any]:
    """The checked values of a new decision; no date means today (Vietnam time)."""
    return _values(
        {"status": decision.status, "reason": decision.reason, "seen_at": decision.seen_at,
         "decided_on": decision.decided_on or timezone.localdate(now)},
        now=now,
    )  # fmt: skip


def check_decision(decision: DecisionData, *, now: datetime) -> None:
    """`InvalidDecision` when the decision would be refused: forms show the service's
    own rule as a form error."""
    _new_values(decision, now=now)


def _stamp(account: Account, *, mode: PrivacyMode, now: datetime) -> None:
    vault.save_with_stamp(account, now=now, fields=[])
    # Cannot fail today (no rule reads decisions); kept so every PUBLIC-mode write ends
    # with it and a later rule cannot silently break that (vault.md → Phase 3).
    vault.ensure_still_visible(account.pk, mode=mode)


def record_decision(
    account: Account, decision: DecisionData, *, mode: PrivacyMode, now: datetime
) -> FollowDecision:
    """Add a decision to an account already resolved by mode (create_account's first
    decision, and `add_decision`)."""
    created = FollowDecision.objects.create(account=account, **_new_values(decision, now=now))
    _stamp(account, mode=mode, now=now)
    return created


@transaction.atomic
def add_decision(
    account_id: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    status: FollowStatus,
    decided_on: date | None = None,
    reason: str = "",
    seen_at: str = "",
) -> FollowDecision:
    account = selectors.get_account(account_id, mode=mode)
    decision = DecisionData(status=status, decided_on=decided_on, reason=reason, seen_at=seen_at)
    return record_decision(account, decision, mode=mode, now=now)


@transaction.atomic
def update_decision(
    decision_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> FollowDecision:
    decision = selectors.get_decision(decision_id, mode=mode)
    values = _values(changes, now=now)
    changed = [key for key, value in values.items() if getattr(decision, key) != value]
    if not changed:  # nothing to change: no write, no sync churn
        return decision
    for key in changed:
        setattr(decision, key, values[key])
    decision.save(update_fields=changed)
    _stamp(decision.account, mode=mode, now=now)
    return decision


@transaction.atomic
def remove_decision(decision_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    decision = selectors.get_decision(decision_id, mode=mode)
    account = decision.account
    decision.delete()
    _stamp(account, mode=mode, now=now)
