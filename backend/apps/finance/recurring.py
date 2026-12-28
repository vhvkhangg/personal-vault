"""Read-only rules and queries for repeats and the 'Cần xem lại' page."""

from __future__ import annotations

import json
from collections import defaultdict
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from hashlib import sha256
from uuid import UUID

from django.db import transaction

from apps.finance import schedule, selectors
from apps.finance.models import LedgerEntry, Recurring, RecurringTurn, TurnState
from apps.vault import selectors as vault
from shared.ids import next_rev
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

REVIEW_PAGE_LIMIT = 100
COMING_DAYS = 7
LOOK_ALIKE_DAYS = 3
RECENT_TURNS_LIMIT = 12


class RecurringNotFound(vault.NotFoundError):
    """No repeat this mode can see with this id."""


@dataclass(frozen=True, slots=True)
class ReviewRow:
    recurring: Recurring
    due_on: date
    turn: RecurringTurn | None
    look_alike: LedgerEntry | None
    state: str


@dataclass(frozen=True, slots=True)
class ReviewList:
    rows: tuple[ReviewRow, ...]
    total: int


@dataclass(frozen=True, slots=True)
class ComingRow:
    recurring: Recurring
    due_on: date


@dataclass(frozen=True, slots=True)
class TurnHistoryRow:
    due_on: date
    state: TurnState
    entry: LedgerEntry | None
    can_reopen: bool
    state_token: str


@dataclass(frozen=True, slots=True)
class TurnHistory:
    rows: tuple[TurnHistoryRow, ...]
    total: int
    has_more: bool


def turn_id(recurring_id: UUID, due_on: date) -> UUID:
    return next_rev(recurring_id, f"turn:{due_on}")


def turn_rev(base: UUID, *, state: TurnState | str, entry_id: UUID | None) -> UUID:
    return next_rev(base, f"{state}:{entry_id}")


def _base_state(recurring: Recurring, due_on: date, turn: RecurringTurn | None) -> str:
    payload = [
        due_on.isoformat(),
        vault.record_token((recurring,)),
        vault.record_token((turn,)) if turn is not None else "",
        str(turn.entry_id or "") if turn is not None else "",
    ]
    return sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def _entry_state(look_alike: LedgerEntry | None) -> str:
    return vault.record_token((look_alike,)) if look_alike is not None else ""


def row_state(
    recurring: Recurring,
    due_on: date,
    *,
    turn: RecurringTurn | None,
    look_alike: LedgerEntry | None,
) -> str:
    return f"{_base_state(recurring, due_on, turn)}-{_entry_state(look_alike)}"


def split_row_state(token: str) -> tuple[str, str] | None:
    if "-" not in token:
        return None
    base, sep, entry = token.partition("-")
    if not sep or not base:
        return None
    return base, entry


def displaced_turn_ids(turns: Iterable[RecurringTurn]) -> set[UUID]:
    """Recorded turns whose transaction an older turn (by due_on, then id) also claims."""
    by_entry: dict[UUID, list[RecurringTurn]] = defaultdict(list)
    for turn in turns:
        if turn.state == TurnState.RECORDED and turn.entry_id is not None:
            by_entry[turn.entry_id].append(turn)
    displaced: set[UUID] = set()
    for claimants in by_entry.values():
        if len(claimants) < 2:
            continue
        claimants.sort(key=lambda t: (t.due_on, t.pk))
        for loser in claimants[1:]:
            displaced.add(loser.pk)
    return displaced


def is_turn_settled(turn: RecurringTurn | None, *, displaced: set[UUID]) -> bool:
    if turn is None:
        return False
    if turn.state == TurnState.SKIPPED:
        return True
    return turn.state == TurnState.RECORDED and turn.pk not in displaced


def matches_look_alike(recurring: Recurring, due_on: date, entry: LedgerEntry) -> bool:
    if entry.flow != recurring.flow:
        return False
    if entry.wallet_id != recurring.wallet_id or entry.to_wallet_id != recurring.to_wallet_id:
        return False
    if abs((entry.occurred_on - due_on).days) > LOOK_ALIKE_DAYS:
        return False
    if recurring.amount is not None:
        return entry.amount == recurring.amount
    return entry.category_id == recurring.category_id


def list_recurring(*, mode: PrivacyMode) -> list[Recurring]:
    rows = selectors.with_recurring_wallet_names(selectors.recurring_rows(mode=mode), mode=mode)
    return sorted(rows, key=lambda row: (vietnamese_sort_key(row.name), row.pk))


def get_recurring(recurring_id: UUID, *, mode: PrivacyMode) -> Recurring:
    repeat = (
        selectors.with_recurring_wallet_names(selectors.recurring_rows(mode=mode), mode=mode)
        .filter(pk=recurring_id)
        .first()
    )
    if repeat is None:
        raise RecurringNotFound
    return repeat


def _waiting_candidates(
    repeats: Sequence[Recurring],
    turns_by_repeat: dict[UUID, dict[date, RecurringTurn]],
    *,
    displaced: set[UUID],
    today: date,
) -> list[tuple[Recurring, date, RecurringTurn | None]]:
    items: list[tuple[Recurring, date, RecurringTurn | None]] = []
    for repeat in repeats:
        turn_map = turns_by_repeat.get(repeat.pk, {})
        end = min(today, repeat.last_on) if repeat.last_on is not None else today
        due_set = set(
            schedule.due_days(
                repeat.first_on, repeat.unit, repeat.every, start=repeat.remind_from, end=end
            )
        )
        for day, existing in turn_map.items():
            if day <= today and not is_turn_settled(existing, displaced=displaced):
                due_set.add(day)
        for day in due_set:
            found_turn = turn_map.get(day)
            if not is_turn_settled(found_turn, displaced=displaced):
                items.append((repeat, day, found_turn))
    items.sort(key=lambda item: (item[1], vietnamese_sort_key(item[0].name), item[0].pk))
    return items


def look_alikes(
    rows: Sequence[tuple[Recurring, date, RecurringTurn | None]],
    *,
    taken: set[UUID],
    mode: PrivacyMode,
) -> dict[tuple[UUID, date], LedgerEntry]:
    """Match look-alike transactions for all waiting rows in one query, nearest day first."""
    if not rows:
        return {}
    min_day = min(day for _, day, _ in rows) - timedelta(days=LOOK_ALIKE_DAYS)
    max_day = max(day for _, day, _ in rows) + timedelta(days=LOOK_ALIKE_DAYS)
    wallet_ids = {repeat.wallet_id for repeat, _, _ in rows}
    candidates = selectors.with_ledger_wallet_names(
        selectors.ledger_rows(mode=mode).filter(
            wallet_id__in=wallet_ids,
            occurred_on__range=(min_day, max_day),
        ),
        mode=mode,
    )
    by_key: dict[tuple[str, UUID, UUID | None], list[LedgerEntry]] = defaultdict(list)
    for entry in candidates:
        if entry.pk not in taken:
            by_key[(entry.flow, entry.wallet_id, entry.to_wallet_id)].append(entry)

    pairs: list[tuple[int, int, date, UUID, tuple[UUID, date], LedgerEntry]] = []
    for row_index, (repeat, due_on, _) in enumerate(rows):
        bucket = by_key.get((repeat.flow, repeat.wallet_id, repeat.to_wallet_id), ())
        for entry in bucket:
            if matches_look_alike(repeat, due_on, entry):
                distance = abs((entry.occurred_on - due_on).days)
                pairs.append(
                    (distance, row_index, entry.occurred_on, entry.pk, (repeat.pk, due_on), entry)
                )
    pairs.sort(key=lambda item: (item[0], item[1], item[2], item[3]))

    assigned_rows: dict[tuple[UUID, date], LedgerEntry] = {}
    used_entries: set[UUID] = set()
    for _, _, _, _, row_key, entry in pairs:
        if row_key in assigned_rows or entry.pk in used_entries:
            continue
        assigned_rows[row_key] = entry
        used_entries.add(entry.pk)
    return assigned_rows


def _turns_by_repeat(turns: Iterable[RecurringTurn]) -> dict[UUID, dict[date, RecurringTurn]]:
    grouped: dict[UUID, dict[date, RecurringTurn]] = defaultdict(dict)
    for turn in turns:
        grouped[turn.recurring_id][turn.due_on] = turn
    return grouped


def _all_waiting_rows(*, mode: PrivacyMode, today: date) -> list[ReviewRow]:
    with transaction.atomic():
        repeats = list_recurring(mode=mode)
        if not repeats:
            return []
        all_turns = list(selectors.recurring_turn_rows(mode=mode))
        displaced = displaced_turn_ids(all_turns)
        taken = selectors.taken_entry_ids()
        turns_by_repeat = _turns_by_repeat(all_turns)
        waiting = _waiting_candidates(repeats, turns_by_repeat, displaced=displaced, today=today)
        suggestions = look_alikes(waiting, taken=taken, mode=mode)
    return [
        ReviewRow(
            recurring=repeat,
            due_on=day,
            turn=turn,
            look_alike=(suggested := suggestions.get((repeat.pk, day))),
            state=row_state(repeat, day, turn=turn, look_alike=suggested),
        )
        for repeat, day, turn in waiting
    ]


def review_rows(
    *, mode: PrivacyMode, today: date, limit: int | None = REVIEW_PAGE_LIMIT
) -> ReviewList:
    all_rows = _all_waiting_rows(mode=mode, today=today)
    shown = all_rows if limit is None else all_rows[:limit]
    return ReviewList(rows=tuple(shown), total=len(all_rows))


def review_row_for(
    recurring_id: UUID, due_on: date, *, mode: PrivacyMode, today: date
) -> ReviewRow | None:
    """Return the waiting row for `(recurring_id, due_on)` with its exact look-alike and token."""
    for row in _all_waiting_rows(mode=mode, today=today):
        if row.recurring.pk == recurring_id and row.due_on == due_on:
            return row
    return None


def waiting_row_state(
    recurring_id: UUID, due_on: date, *, mode: PrivacyMode, today: date
) -> str | None:
    row = review_row_for(recurring_id, due_on, mode=mode, today=today)
    return None if row is None else row.state


def count_review_rows(*, mode: PrivacyMode, today: date) -> int:
    with transaction.atomic():
        repeats = list(selectors.recurring_rows(mode=mode))
        if not repeats:
            return 0
        all_turns = list(selectors.recurring_turn_rows(mode=mode))
    displaced = displaced_turn_ids(all_turns)
    turns_by_repeat = _turns_by_repeat(all_turns)
    return len(_waiting_candidates(repeats, turns_by_repeat, displaced=displaced, today=today))


def coming_rows(*, mode: PrivacyMode, today: date) -> tuple[ComingRow, ...]:
    """Scheduled days in the next 7 days after `today`, read-only."""
    tomorrow = today + timedelta(days=1)
    seventh = today + timedelta(days=COMING_DAYS)
    with transaction.atomic():
        repeats = list_recurring(mode=mode)
        if not repeats:
            return ()
        all_turns = list(selectors.recurring_turn_rows(mode=mode))
    displaced = displaced_turn_ids(all_turns)
    turns_by_repeat = _turns_by_repeat(all_turns)

    coming: list[ComingRow] = []
    for repeat in repeats:
        start = max(tomorrow, repeat.remind_from)
        end = min(seventh, repeat.last_on) if repeat.last_on is not None else seventh
        turn_map = turns_by_repeat.get(repeat.pk, {})
        for day in schedule.due_days(
            repeat.first_on, repeat.unit, repeat.every, start=start, end=end
        ):
            if not is_turn_settled(turn_map.get(day), displaced=displaced):
                coming.append(ComingRow(recurring=repeat, due_on=day))
    coming.sort(
        key=lambda row: (row.due_on, vietnamese_sort_key(row.recurring.name), row.recurring.pk)
    )
    return tuple(coming)


def next_due_for_list(
    repeats: Sequence[Recurring], *, mode: PrivacyMode, today: date
) -> dict[UUID, date | None]:
    """Earliest unsettled due day (<= today), else next upcoming scheduled day (> today)."""
    if not repeats:
        return {}
    all_turns = list(selectors.recurring_turn_rows(mode=mode))
    displaced = displaced_turn_ids(all_turns)
    turns_by_repeat = _turns_by_repeat(all_turns)

    result: dict[UUID, date | None] = {}
    for repeat in repeats:
        turn_map = turns_by_repeat.get(repeat.pk, {})
        waiting = _waiting_candidates(
            (repeat,), {repeat.pk: turn_map}, displaced=displaced, today=today
        )
        if waiting:
            result[repeat.pk] = waiting[0][1]
            continue
        cursor = max(today + timedelta(days=1), repeat.remind_from)
        next_day: date | None = None
        while True:
            candidate = schedule.next_due_day(
                repeat.first_on,
                repeat.unit,
                repeat.every,
                start=cursor,
                last_on=repeat.last_on,
            )
            if candidate is None:
                break
            if not is_turn_settled(turn_map.get(candidate), displaced=displaced):
                next_day = candidate
                break
            cursor = candidate + timedelta(days=1)
        result[repeat.pk] = next_day
    return result


def recurring_turns(
    repeat: Recurring,
    *,
    mode: PrivacyMode,
    today: date,
    limit: int | None = RECENT_TURNS_LIMIT,
) -> TurnHistory:
    """Past/due days for one repeat (newest first), with settled state and reopen token."""
    with transaction.atomic():
        all_turns = list(selectors.recurring_turn_rows(mode=mode))
        displaced = displaced_turn_ids(all_turns)
        own_turns = {turn.due_on: turn for turn in all_turns if turn.recurring_id == repeat.pk}
        entry_ids = [
            turn.entry_id
            for turn in own_turns.values()
            if turn.entry_id is not None and turn.pk not in displaced
        ]
        visible_entries = (
            selectors.with_ledger_wallet_names(
                selectors.ledger_rows(mode=mode).filter(pk__in=entry_ids), mode=mode
            ).in_bulk()
            if entry_ids
            else {}
        )
        end = min(today, repeat.last_on) if repeat.last_on is not None else today
        days = set(
            schedule.due_days(
                repeat.first_on, repeat.unit, repeat.every, start=repeat.remind_from, end=end
            )
        )
        days.update(own_turns)
        waiting_tokens: dict[date, str] = {}
        if any(not is_turn_settled(own_turns.get(day), displaced=displaced) for day in days):
            for row in _all_waiting_rows(mode=mode, today=today):
                if row.recurring.pk == repeat.pk:
                    waiting_tokens[row.due_on] = row.state

    ordered_days = sorted(days, reverse=True)
    total = len(ordered_days)
    shown_days = ordered_days if limit is None else ordered_days[:limit]
    rows: list[TurnHistoryRow] = []
    for day in shown_days:
        turn = own_turns.get(day)
        if turn is not None and is_turn_settled(turn, displaced=displaced):
            state = TurnState(turn.state)
            entry = (
                visible_entries.get(turn.entry_id)
                if state is TurnState.RECORDED and turn.entry_id is not None
                else None
            )
            rows.append(
                TurnHistoryRow(
                    due_on=day,
                    state=state,
                    entry=entry,
                    can_reopen=True,
                    state_token=row_state(repeat, day, turn=turn, look_alike=None),
                )
            )
        else:
            rows.append(
                TurnHistoryRow(
                    due_on=day,
                    state=TurnState.OPEN,
                    entry=None,
                    can_reopen=False,
                    state_token=waiting_tokens.get(
                        day, row_state(repeat, day, turn=turn, look_alike=None)
                    ),
                )
            )
    return TurnHistory(rows=tuple(rows), total=total, has_more=limit is not None and total > limit)
