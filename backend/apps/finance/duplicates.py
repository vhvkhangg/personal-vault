"""Read-only detection of transactions possibly entered twice
(docs/modules/finance.md → Possible duplicates)."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date, timedelta
from uuid import UUID

from django.db import transaction
from django.db.models import Q

from apps.finance import selectors
from apps.finance.models import LedgerEntry, LedgerFlow
from shared.privacy import PrivacyMode

NEAR_DAYS = 3

_ROW_FIELDS = (
    "pk",
    "flow",
    "wallet_id",
    "to_wallet_id",
    "amount",
    "to_amount",
    "occurred_on",
    "not_duplicate",
)


@dataclass(frozen=True, slots=True)
class DuplicateRow:
    id: UUID
    flow: str
    wallet_id: UUID
    to_wallet_id: UUID | None
    amount: int
    to_amount: int | None
    occurred_on: date
    not_duplicate: bool


@dataclass(frozen=True, slots=True)
class DuplicateList:
    total: int
    groups: tuple[tuple[LedgerEntry, ...], ...]


def _legs(row: DuplicateRow) -> tuple[tuple[UUID, str, int], ...]:
    if row.flow == LedgerFlow.EXPENSE:
        return ((row.wallet_id, "out", row.amount),)
    if row.flow == LedgerFlow.INCOME:
        return ((row.wallet_id, "in", row.amount),)
    if row.to_wallet_id is None or row.to_amount is None:
        return ()
    return ((row.wallet_id, "out", row.amount), (row.to_wallet_id, "in", row.to_amount))


def _same_move(first: DuplicateRow, second: DuplicateRow) -> bool:
    if first.flow == LedgerFlow.TRANSFER and second.flow == LedgerFlow.TRANSFER:
        return first.wallet_id == second.wallet_id and first.to_wallet_id == second.to_wallet_id
    return True


def _matches(first: DuplicateRow, second: DuplicateRow) -> bool:
    if first.id == second.id:
        return False
    if abs((first.occurred_on - second.occurred_on).days) > NEAR_DAYS:
        return False
    if not _same_move(first, second):
        return False
    other_legs = _legs(second)
    return any(leg in other_legs for leg in _legs(first))


def _is_pair(first: DuplicateRow, second: DuplicateRow) -> bool:
    return not (first.not_duplicate and second.not_duplicate) and _matches(first, second)


def _row_from_tuple(
    row: tuple[UUID, str, UUID, UUID | None, int, int | None, date, bool],
) -> DuplicateRow:
    pk, flow, wallet_id, to_wallet_id, amount, to_amount, occurred_on, not_duplicate = row
    return DuplicateRow(
        id=pk,
        flow=flow,
        wallet_id=wallet_id,
        to_wallet_id=to_wallet_id,
        amount=amount,
        to_amount=to_amount,
        occurred_on=occurred_on,
        not_duplicate=not_duplicate,
    )


def _as_row(entry: LedgerEntry) -> DuplicateRow:
    return DuplicateRow(
        id=entry.pk,
        flow=entry.flow,
        wallet_id=entry.wallet_id,
        to_wallet_id=entry.to_wallet_id,
        amount=entry.amount,
        to_amount=entry.to_amount,
        occurred_on=entry.occurred_on,
        not_duplicate=entry.not_duplicate,
    )


def find_duplicate_groups(rows: Iterable[DuplicateRow]) -> list[list[UUID]]:
    """Return ids grouped by the 3-day same-leg pair rule, newest group and row first."""
    items = list(rows)
    by_leg: dict[tuple[UUID, str, int], list[int]] = defaultdict(list)
    for index, row in enumerate(items):
        for leg in _legs(row):
            by_leg[leg].append(index)

    parent = list(range(len(items)))

    def find(node: int) -> int:
        while parent[node] != node:
            parent[node] = parent[parent[node]]
            node = parent[node]
        return node

    def union(first: int, second: int) -> None:
        root_a, root_b = find(first), find(second)
        if root_a != root_b:
            parent[root_b] = root_a

    for bucket in by_leg.values():
        if len(bucket) < 2:
            continue
        bucket.sort(key=lambda idx: items[idx].occurred_on)
        left = 0
        for pos, idx_right in enumerate(bucket):
            right_row = items[idx_right]
            while (right_row.occurred_on - items[bucket[left]].occurred_on).days > NEAR_DAYS:
                left += 1
            for prior in range(left, pos):
                idx_left = bucket[prior]
                if find(idx_left) == find(idx_right):
                    continue
                if _is_pair(items[idx_left], right_row):
                    union(idx_left, idx_right)

    components: dict[int, list[DuplicateRow]] = defaultdict(list)
    for index, row in enumerate(items):
        components[find(index)].append(row)

    groups = [group for group in components.values() if len(group) >= 2]
    for group in groups:
        group.sort(key=lambda row: (row.occurred_on, row.id), reverse=True)
    groups.sort(key=lambda group: (group[0].occurred_on, group[0].id), reverse=True)
    return [[row.id for row in group] for group in groups]


def _duplicate_id_groups(*, mode: PrivacyMode) -> list[list[UUID]]:
    raw = selectors.ledger_rows(mode=mode).values_list(*_ROW_FIELDS)
    return find_duplicate_groups(_row_from_tuple(row) for row in raw)


def count_duplicate_groups(*, mode: PrivacyMode) -> int:
    return len(_duplicate_id_groups(mode=mode))


def grouped_ids(*, mode: PrivacyMode) -> set[UUID]:
    return {entry_id for group in _duplicate_id_groups(mode=mode) for entry_id in group}


def duplicate_group_for(entry_id: UUID, *, mode: PrivacyMode) -> tuple[LedgerEntry, ...]:
    """Return the rows of the duplicate group holding `entry_id`, or an empty tuple."""
    with transaction.atomic(savepoint=False):
        group = next((ids for ids in _duplicate_id_groups(mode=mode) if entry_id in ids), None)
        if group is None:
            return ()
        by_id = selectors.with_ledger_wallet_names(
            selectors.ledger_rows(mode=mode),
            mode=mode,
        ).in_bulk(group)
    return tuple(by_id[pk] for pk in group)


def direct_duplicates(entry: LedgerEntry, *, mode: PrivacyMode) -> list[LedgerEntry]:
    """Visible rows that match `entry` directly, regardless of the mark."""
    target = _as_row(entry)
    window = (
        entry.occurred_on - timedelta(days=NEAR_DAYS),
        entry.occurred_on + timedelta(days=NEAR_DAYS),
    )
    amounts = [entry.amount]
    if entry.to_amount is not None and entry.to_amount != entry.amount:
        amounts.append(entry.to_amount)
    rows = (
        selectors.ledger_rows(mode=mode)
        .filter(occurred_on__range=window)
        .filter(Q(amount__in=amounts) | Q(to_amount__in=amounts))
        .exclude(pk=entry.pk)
        .order_by("pk")
    )
    return [row for row in rows if _matches(target, _as_row(row))]


def duplicate_groups(*, mode: PrivacyMode, limit: int | None = None) -> DuplicateList:
    # Sync may update the ledger between the scan and loading the full rows.
    with transaction.atomic(savepoint=False):
        all_groups = _duplicate_id_groups(mode=mode)
        total = len(all_groups)
        shown = all_groups if limit is None else all_groups[:limit]
        if not shown:
            return DuplicateList(total=total, groups=())
        ids = [entry_id for group in shown for entry_id in group]
        by_id = selectors.with_ledger_wallet_names(
            selectors.ledger_rows(mode=mode),
            mode=mode,
        ).in_bulk(ids)
    groups = tuple(tuple(by_id[entry_id] for entry_id in group) for group in shown)
    return DuplicateList(total=total, groups=groups)
