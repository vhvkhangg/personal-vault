"""Read-only comparison of wallet checks against the visible ledger
(docs/modules/finance.md → Wallet checks)."""

from __future__ import annotations

from bisect import bisect_left, bisect_right
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date
from enum import StrEnum
from uuid import UUID

from django.db import transaction
from django.db.models import Q
from django.utils import timezone

from apps.finance import selectors
from apps.finance.models import LedgerEntry, LedgerFlow, WalletCheck
from apps.vault import selectors as vault
from shared.ids import made_at
from shared.money import AMOUNT_LIMIT
from shared.privacy import PrivacyMode

ENTRY_LIMIT = 200
HINT_LIMIT = 20

_MOVE_FIELDS = ("pk", "flow", "wallet_id", "to_wallet_id", "amount", "to_amount", "occurred_on")


class CheckState(StrEnum):
    MATCHED = "matched"
    OFF = "off"
    BEFORE_START = "before_start"


class HintReason(StrEnum):
    EXTRA = "extra"
    WRONG_WAY = "wrong_way"
    OTHER_WALLET = "other_wallet"


@dataclass(frozen=True, slots=True)
class WalletMove:
    occurred_on: date
    id: UUID
    amount: int


@dataclass(frozen=True, slots=True)
class CheckInput:
    id: UUID
    checked_on: date
    balance: int


@dataclass(frozen=True, slots=True)
class ComparedCheck:
    state: CheckState
    ledger_balance: int | None
    difference: int | None
    after_match_ids: tuple[UUID, ...]
    entered_after: bool


@dataclass(frozen=True, slots=True)
class CheckResult:
    check: WalletCheck
    state: CheckState
    ledger_balance: int | None
    difference: int | None


@dataclass(frozen=True, slots=True)
class Hint:
    entry: LedgerEntry
    reason: HintReason


@dataclass(frozen=True, slots=True)
class CheckDetail:
    result: CheckResult
    since: WalletCheck | None
    later_match: WalletCheck | None
    entries: tuple[LedgerEntry, ...]
    entry_count: int
    hints: tuple[Hint, ...]
    more_hints: bool
    entered_after: bool


def compare_wallet_checks(
    *,
    opening_balance: int,
    opened_on: date,
    checks: Iterable[CheckInput],
    moves: Iterable[WalletMove],
) -> dict[UUID, ComparedCheck]:
    """Compare one wallet's checks against its opening balance and signed moves.

    Uses sorted moves, running sums and `bisect` so each check only inspects its own day.
    """
    sorted_moves = sorted(moves, key=lambda move: (move.occurred_on, move.id))
    dates = [move.occurred_on for move in sorted_moves]
    keys = [(move.occurred_on, move.id) for move in sorted_moves]
    prefix = [opening_balance]
    running = opening_balance
    for move in sorted_moves:
        running += move.amount
        prefix.append(running)

    results: dict[UUID, ComparedCheck] = {}
    for item in checks:
        if item.checked_on < opened_on:
            results[item.id] = ComparedCheck(CheckState.BEFORE_START, None, None, (), False)
            continue
        day_start = bisect_left(dates, item.checked_on)
        day_end = bisect_right(dates, item.checked_on)
        end_balance = prefix[day_end]
        created = made_at(item.id)
        same_day_typed = created is not None and timezone.localdate(created) == item.checked_on
        if not same_day_typed:
            if item.balance == end_balance:
                results[item.id] = ComparedCheck(CheckState.MATCHED, end_balance, 0, (), False)
            else:
                results[item.id] = ComparedCheck(
                    CheckState.OFF, end_balance, item.balance - end_balance, (), False
                )
            continue
        before_end = bisect_left(keys, (item.checked_on, item.id), lo=day_start, hi=day_end)
        matched_index = next(
            (idx for idx in range(day_end, before_end - 1, -1) if prefix[idx] == item.balance),
            None,
        )
        if matched_index is not None:
            after_ids = tuple(move.id for move in reversed(sorted_moves[matched_index:day_end]))
            results[item.id] = ComparedCheck(CheckState.MATCHED, item.balance, 0, after_ids, False)
        else:
            after_start = bisect_right(keys, (item.checked_on, item.id), lo=before_end, hi=day_end)
            results[item.id] = ComparedCheck(
                CheckState.OFF,
                end_balance,
                item.balance - end_balance,
                (),
                after_start < day_end,
            )
    return results


def _moves_by_wallet(
    wallet_ids: set[UUID], *, mode: PrivacyMode, up_to: date | None = None
) -> dict[UUID, list[WalletMove]]:
    by_wallet: dict[UUID, list[WalletMove]] = defaultdict(list)
    if not wallet_ids:
        return by_wallet
    rows = selectors.ledger_rows(mode=mode).filter(
        Q(wallet_id__in=wallet_ids) | Q(to_wallet_id__in=wallet_ids)
    )
    if up_to is not None:
        rows = rows.filter(occurred_on__lte=up_to)
    for pk, flow, wallet_id, to_wallet_id, amount, to_amount, occurred_on in rows.order_by(
        "occurred_on", "pk"
    ).values_list(*_MOVE_FIELDS):
        if wallet_id in wallet_ids:
            signed = amount if flow == LedgerFlow.INCOME else -amount
            by_wallet[wallet_id].append(WalletMove(occurred_on=occurred_on, id=pk, amount=signed))
        if flow == LedgerFlow.TRANSFER and to_wallet_id in wallet_ids and to_amount is not None:
            by_wallet[to_wallet_id].append(
                WalletMove(occurred_on=occurred_on, id=pk, amount=to_amount)
            )
    return by_wallet


def _evaluate_wallet(
    wallet_checks_list: Sequence[WalletCheck], moves: Sequence[WalletMove]
) -> tuple[list[CheckResult], dict[UUID, ComparedCheck]]:
    wallet = wallet_checks_list[0].wallet
    compared = compare_wallet_checks(
        opening_balance=wallet.opening_balance,
        opened_on=wallet.opened_on,
        checks=[CheckInput(c.pk, c.checked_on, c.balance) for c in wallet_checks_list],
        moves=moves,
    )
    results = [
        CheckResult(
            check=row,
            state=compared[row.pk].state,
            ledger_balance=compared[row.pk].ledger_balance,
            difference=compared[row.pk].difference,
        )
        for row in wallet_checks_list
    ]
    return results, compared


def _other_wallet_hints(
    wallet_id: UUID,
    currency_id: UUID,
    *,
    mode: PrivacyMode,
    diff: int,
    date_from: date,
    date_to: date,
) -> list[tuple[date, UUID, HintReason]]:
    amount = abs(diff)
    if amount == 0 or amount >= AMOUNT_LIMIT:
        return []
    rows = (
        selectors.ledger_rows(mode=mode)
        .filter(occurred_on__range=(date_from, date_to))
        .filter(
            ~Q(wallet_id=wallet_id) & (Q(to_wallet_id__isnull=True) | ~Q(to_wallet_id=wallet_id))
        )
    )
    if diff < 0:
        leg = Q(
            flow__in=(LedgerFlow.EXPENSE, LedgerFlow.TRANSFER),
            wallet__currency_id=currency_id,
            amount=amount,
        )
    else:
        leg = Q(flow=LedgerFlow.INCOME, wallet__currency_id=currency_id, amount=amount) | Q(
            flow=LedgerFlow.TRANSFER, to_wallet__currency_id=currency_id, to_amount=amount
        )
    found = (
        rows.filter(leg)
        .order_by("-occurred_on", "-pk")
        .values_list("occurred_on", "pk")[: HINT_LIMIT + 1]
    )
    return [(day, pk, HintReason.OTHER_WALLET) for day, pk in found]


def wallet_checks(wallet_id: UUID, *, mode: PrivacyMode) -> list[CheckResult]:
    """Every check of one visible wallet, newest first (`checked_on`, then id)."""
    results: list[CheckResult] | None = None
    with transaction.atomic(savepoint=False):
        wallet = selectors.wallet_rows(mode=mode).filter(pk=wallet_id).first()
        if wallet is not None:
            rows = list(selectors.wallet_check_rows(mode=mode).filter(wallet_id=wallet.pk))
            if not rows:
                results = []
            else:
                has_comparable = any(row.checked_on >= wallet.opened_on for row in rows)
                moves = (
                    _moves_by_wallet({wallet.pk}, mode=mode, up_to=rows[0].checked_on)[wallet.pk]
                    if has_comparable
                    else []
                )
                results, _ = _evaluate_wallet(rows, moves)
    if results is None:
        raise vault.EntryNotFound
    return results


def latest_results(wallet_ids: Sequence[UUID], *, mode: PrivacyMode) -> dict[UUID, CheckResult]:
    """Newest comparable check per wallet; skips the ledger query when none exists."""
    ids = list(dict.fromkeys(wallet_ids))
    if not ids:
        return {}
    with transaction.atomic(savepoint=False):
        rows = list(selectors.wallet_check_rows(mode=mode).filter(wallet_id__in=ids))
        newest: dict[UUID, WalletCheck] = {}
        for row in rows:
            if row.wallet_id not in newest and row.checked_on >= row.wallet.opened_on:
                newest[row.wallet_id] = row
        if not newest:
            return {}
        max_date = max(row.checked_on for row in newest.values())
        moves_by_wallet = _moves_by_wallet(set(newest), mode=mode, up_to=max_date)
        latest = {
            wid: _evaluate_wallet((row,), moves_by_wallet[wid])[0][0] for wid, row in newest.items()
        }
    return latest


def _build_check_detail(target: WalletCheck, *, mode: PrivacyMode) -> CheckDetail:
    wallet = target.wallet
    if target.checked_on < wallet.opened_on:
        return CheckDetail(
            result=CheckResult(target, CheckState.BEFORE_START, None, None),
            since=None,
            later_match=None,
            entries=(),
            entry_count=0,
            hints=(),
            more_hints=False,
            entered_after=False,
        )
    rows = list(selectors.wallet_check_rows(mode=mode).filter(wallet_id=wallet.pk))
    moves = _moves_by_wallet({wallet.pk}, mode=mode, up_to=rows[0].checked_on)[wallet.pk]
    results, compared = _evaluate_wallet(rows, moves)
    pos = next(idx for idx, res in enumerate(results) if res.check.pk == target.pk)
    result = results[pos]
    comp = compared[target.pk]
    since = next((res.check for res in results[pos + 1 :] if res.state is CheckState.MATCHED), None)
    later_match = (
        next((res.check for res in results[:pos] if res.state is CheckState.MATCHED), None)
        if result.state is CheckState.OFF
        else None
    )
    shown_entry_ids: list[UUID]
    shown_hints: list[tuple[date, UUID, HintReason]] = []
    more_hints = False
    if result.state is CheckState.MATCHED:
        entry_count = len(comp.after_match_ids)
        shown_entry_ids = list(comp.after_match_ids[:ENTRY_LIMIT])
    else:
        in_range = [
            move
            for move in moves
            if move.occurred_on <= target.checked_on
            and (since is None or move.occurred_on >= since.checked_on)
        ]
        entry_count = len(in_range)
        shown_entry_ids = [move.id for move in reversed(in_range)][:ENTRY_LIMIT]
        diff = result.difference
        candidates: list[tuple[date, UUID, HintReason]] = []
        if diff is not None:
            for move in in_range:
                if -move.amount == diff:
                    candidates.append((move.occurred_on, move.id, HintReason.EXTRA))
                elif -2 * move.amount == diff:
                    candidates.append((move.occurred_on, move.id, HintReason.WRONG_WAY))
            candidates.extend(
                _other_wallet_hints(
                    wallet.pk,
                    wallet.currency_id,
                    mode=mode,
                    diff=diff,
                    date_from=since.checked_on if since is not None else wallet.opened_on,
                    date_to=target.checked_on,
                )
            )
        candidates.sort(key=lambda item: (item[0], item[1]), reverse=True)
        more_hints = len(candidates) > HINT_LIMIT
        shown_hints = candidates[:HINT_LIMIT]

    needed_ids = list(
        dict.fromkeys([*shown_entry_ids, *(entry_id for _, entry_id, _ in shown_hints)])
    )
    by_id = (
        selectors.with_ledger_wallet_names(selectors.ledger_rows(mode=mode), mode=mode).in_bulk(
            needed_ids
        )
        if needed_ids
        else {}
    )
    return CheckDetail(
        result=result,
        since=since,
        later_match=later_match,
        entries=tuple(by_id[entry_id] for entry_id in shown_entry_ids),
        entry_count=entry_count,
        hints=tuple(
            Hint(entry=by_id[entry_id], reason=reason) for _, entry_id, reason in shown_hints
        ),
        more_hints=more_hints,
        entered_after=comp.entered_after,
    )


def check_detail(
    check_id: UUID, *, mode: PrivacyMode, wallet_id: UUID | None = None
) -> CheckDetail:
    """Full result for one check: last match, later match, entries in range, and hints."""
    # Sync may update the ledger or checks between the scan and loading the full rows.
    # Raise outside `atomic(savepoint=False)` so a 404 never marks an outer transaction broken.
    detail: CheckDetail | None = None
    with transaction.atomic(savepoint=False):
        rows = selectors.wallet_check_rows(mode=mode).filter(pk=check_id)
        if wallet_id is not None:
            rows = rows.filter(wallet_id=wallet_id)
        target = rows.first()
        if target is not None:
            detail = _build_check_detail(target, mode=mode)
    if detail is None:
        raise selectors.WalletCheckNotFound
    return detail
