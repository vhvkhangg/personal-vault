"""Possible duplicate ledger entries: pair rules, grouping, marking, and service guards."""

from __future__ import annotations

from collections import defaultdict
from datetime import UTC, date, datetime, timedelta
from typing import Any
from uuid import UUID

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.finance import duplicates, selectors, services
from apps.finance.duplicates import NEAR_DAYS, DuplicateRow, find_duplicate_groups
from apps.finance.models import CategoryFlow, LedgerEntry, LedgerFlow
from apps.finance.tests.factories import (
    NOW,
    PRIVATE,
    PUBLIC,
    book,
    currency_id,
    make_category,
    make_wallet,
    receive_ledger_entry,
    transfer,
)
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id, next_rev

pytestmark = pytest.mark.django_db
START = date(2026, 1, 1)
DAY = date(2026, 12, 25)
LATER = datetime(2026, 12, 26, 18, tzinfo=UTC)  # 27/12 in Vietnam


def _group_ids(*, mode: Any = PUBLIC) -> list[list[UUID]]:
    result = duplicates.duplicate_groups(mode=mode)
    assert result.total == len(result.groups)
    return [[entry.pk for entry in group] for group in result.groups]


def _make_row(
    idx: int,
    *,
    flow: str,
    wallet_id: UUID,
    to_wallet_id: UUID | None,
    amount: int,
    to_amount: int | None,
    occurred_on: date,
    not_duplicate: bool,
) -> DuplicateRow:
    return DuplicateRow(
        id=UUID(int=(1 << 80) | (7 << 76) | (0b10 << 62) | idx),
        flow=flow,
        wallet_id=wallet_id,
        to_wallet_id=to_wallet_id,
        amount=amount,
        to_amount=to_amount,
        occurred_on=occurred_on,
        not_duplicate=not_duplicate,
    )


def _reference_pair(a: DuplicateRow, b: DuplicateRow) -> bool:
    if a.not_duplicate and b.not_duplicate:
        return False
    if abs((a.occurred_on - b.occurred_on).days) > NEAR_DAYS:
        return False
    if (
        a.flow == LedgerFlow.TRANSFER
        and b.flow == LedgerFlow.TRANSFER
        and (a.wallet_id != b.wallet_id or a.to_wallet_id != b.to_wallet_id)
    ):
        return False

    def legs(row: DuplicateRow) -> set[tuple[UUID, str, int]]:
        if row.flow == LedgerFlow.EXPENSE:
            return {(row.wallet_id, "out", row.amount)}
        if row.flow == LedgerFlow.INCOME:
            return {(row.wallet_id, "in", row.amount)}
        assert row.to_wallet_id is not None
        assert row.to_amount is not None
        return {(row.wallet_id, "out", row.amount), (row.to_wallet_id, "in", row.to_amount)}

    return bool(legs(a) & legs(b))


def _brute_force_groups(rows: list[DuplicateRow]) -> list[list[UUID]]:
    adj: dict[int, set[int]] = defaultdict(set)
    for i, a in enumerate(rows):
        for j in range(i + 1, len(rows)):
            if _reference_pair(a, rows[j]):
                adj[i].add(j)
                adj[j].add(i)
    seen: set[int] = set()
    groups: list[list[DuplicateRow]] = []
    for i in range(len(rows)):
        if i in seen or i not in adj:
            continue
        stack, component = [i], []
        seen.add(i)
        while stack:
            node = stack.pop()
            component.append(rows[node])
            for nxt in adj[node]:
                if nxt not in seen:
                    seen.add(nxt)
                    stack.append(nxt)
        component.sort(key=lambda row: (row.occurred_on, row.id), reverse=True)
        groups.append(component)
    groups.sort(key=lambda grp: (grp[0].occurred_on, grp[0].id), reverse=True)
    return [[row.id for row in grp] for grp in groups]


# --- pair rules -----------------------------------------------------------------------------


def test_pair_same_day_three_days_and_four_days_apart() -> None:
    wallet = make_wallet(opened_on=START)
    food = make_category("Ăn uống thử")
    coffee = make_category("Cà phê thử")

    first = services.create_ledger_entry(
        mode=PRIVATE, now=LATER, flow=LedgerFlow.EXPENSE, wallet_id=wallet.pk,
        category_id=food.pk, amount="45000", occurred_on=date(2026, 12, 10), note="Ghi chú A",
    )  # fmt: skip
    same_day = services.create_ledger_entry(
        mode=PRIVATE, now=LATER, flow=LedgerFlow.EXPENSE, wallet_id=wallet.pk,
        category_id=coffee.pk, amount="45000", occurred_on=date(2026, 12, 10), note="Ghi chú B",
    )  # fmt: skip
    assert _group_ids() == [[same_day.pk, first.pk]]

    services.delete_ledger_entry(same_day.pk, mode=PRIVATE)
    three_days = services.create_ledger_entry(
        mode=PRIVATE, now=LATER, flow=LedgerFlow.EXPENSE, wallet_id=wallet.pk,
        category_id=food.pk, amount="45000", occurred_on=date(2026, 12, 13), note="",
    )  # fmt: skip
    assert _group_ids() == [[three_days.pk, first.pk]]

    services.delete_ledger_entry(three_days.pk, mode=PRIVATE)
    services.create_ledger_entry(
        mode=PRIVATE,
        now=LATER,
        flow=LedgerFlow.EXPENSE,
        wallet_id=wallet.pk,
        category_id=food.pk,
        amount="45000",
        occurred_on=date(2026, 12, 14),
        note="",
    )
    assert _group_ids() == []
    assert duplicates.count_duplicate_groups(mode=PUBLIC) == 0


def test_pair_distinguishes_wallet_amount_direction_and_currency() -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    bank = make_wallet("Ngân hàng", opened_on=START)
    usd = make_wallet("Ví USD", opened_on=START, currency_id=currency_id("USD"))
    expense = make_category("Chi thử")
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)

    book(cash, expense, "45000", occurred_on=date(2026, 12, 1))
    # Another wallet, same amount
    book(bank, expense, "45000", occurred_on=date(2026, 12, 1))
    # Same wallet, another amount
    book(cash, expense, "46000", occurred_on=date(2026, 12, 1))
    # Same wallet and amount, Chi vs Thu
    book(cash, income, "45000", occurred_on=date(2026, 12, 1))
    # Same number in wallets of two currencies (100 VND vs 1.00 USD = 100 minor units, and 100 USD)
    book(cash, expense, "100", occurred_on=date(2026, 12, 1))
    book(usd, expense, "1.00", occurred_on=date(2026, 12, 1))
    book(usd, expense, "100.00", occurred_on=date(2026, 12, 1))
    # Monthly fee on the 1st of two months: too far apart
    book(bank, expense, "65000", occurred_on=date(2026, 11, 1))
    book(bank, expense, "65000", occurred_on=date(2026, 12, 1))

    assert _group_ids() == []


def test_pair_rules_for_transfers() -> None:
    bank = make_wallet("Ngân hàng", opened_on=START)
    cash = make_wallet("Tiền mặt", opened_on=START)
    savings = make_wallet("Tiết kiệm", opened_on=START)
    usd = make_wallet("Ví USD", opened_on=START, currency_id=currency_id("USD"))
    expense = make_category("Chi thử")
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)

    # Transfer twice (same A -> B): listed
    t1 = transfer(bank, cash, "1000000", occurred_on=date(2026, 10, 1))
    t2 = transfer(bank, cash, "1000000", occurred_on=date(2026, 10, 3))
    assert _group_ids() == [[t2.pk, t1.pk]]
    services.delete_ledger_entry(t2.pk, mode=PRIVATE)

    # Transfers to two different wallets (A -> B and A -> C): not listed
    t_other_dest = transfer(bank, savings, "1000000", occurred_on=date(2026, 10, 1))
    assert _group_ids() == []
    services.delete_ledger_entry(t_other_dest.pk, mode=PRIVATE)

    # Transfer A -> B and transfer B -> A: not listed
    t_reverse = transfer(cash, bank, "1000000", occurred_on=date(2026, 10, 1))
    assert _group_ids() == []
    services.delete_ledger_entry(t_reverse.pk, mode=PRIVATE)

    # Transfer with a Chi from its sending wallet: listed
    chi = book(bank, expense, "1000000", occurred_on=date(2026, 10, 1))
    assert _group_ids() == [[chi.pk, t1.pk]]
    services.delete_ledger_entry(chi.pk, mode=PRIVATE)

    # Transfer with a Thu into its receiving wallet: listed
    thu = book(cash, income, "1000000", occurred_on=date(2026, 10, 1))
    assert _group_ids() == [[thu.pk, t1.pk]]
    services.delete_ledger_entry(thu.pk, mode=PRIVATE)
    services.delete_ledger_entry(t1.pk, mode=PRIVATE)

    # Cross-currency transfers A -> B with same amount sent and another received: listed
    fx1 = transfer(usd, bank, "100.00", to_amount="2540000", occurred_on=date(2026, 11, 1))
    fx2 = transfer(usd, bank, "100.00", to_amount="2550000", occurred_on=date(2026, 11, 2))
    assert _group_ids() == [[fx2.pk, fx1.pk]]


# --- groups & ordering ----------------------------------------------------------------------


def test_groups_chain_and_order_newest_first() -> None:
    bank = make_wallet("Ngân hàng", opened_on=START)
    cash = make_wallet("Tiền mặt", opened_on=START)
    expense = make_category("Chi thử")
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)

    # Five days in a row -> one group of 5 (newest first)
    coffee = [
        services.create_ledger_entry(
            mode=PRIVATE,
            now=LATER,
            flow=LedgerFlow.EXPENSE,
            wallet_id=cash.pk,
            category_id=expense.pk,
            amount="45000",
            occurred_on=date(2026, 12, day),
            note="",
        )
        for day in range(21, 26)
    ]

    # Transfer with a Chi on one side and a Thu on the other -> one group of 3 (older than coffee)
    moved = transfer(bank, cash, "2000000", occurred_on=date(2026, 12, 10))
    out_chi = book(bank, expense, "2000000", occurred_on=date(2026, 12, 11))
    in_thu = book(cash, income, "2000000", occurred_on=date(2026, 12, 12))

    # Another group whose newest entry is also 25/12, created after coffee[-1] -> first.
    late_old = services.create_ledger_entry(
        mode=PRIVATE, now=LATER, flow=LedgerFlow.EXPENSE, wallet_id=bank.pk,
        category_id=expense.pk, amount="99000", occurred_on=date(2026, 12, 24), note="",
    )  # fmt: skip
    late_new = services.create_ledger_entry(
        mode=PRIVATE, now=LATER, flow=LedgerFlow.EXPENSE, wallet_id=bank.pk,
        category_id=expense.pk, amount="99000", occurred_on=date(2026, 12, 25), note="",
    )  # fmt: skip

    assert _group_ids() == [
        [late_new.pk, late_old.pk],
        [row.pk for row in reversed(coffee)],
        [in_thu.pk, out_chi.pk, moved.pk],
    ]
    limited = duplicates.duplicate_groups(mode=PUBLIC, limit=2)
    assert limited.total == 3
    assert [[e.pk for e in g] for g in limited.groups] == [
        [late_new.pk, late_old.pk],
        [row.pk for row in reversed(coffee)],
    ]


@st.composite
def _row_list(draw: st.DrawFn) -> list[DuplicateRow]:
    wallets = [UUID(int=(2 << 80) | (7 << 76) | (0b10 << 62) | i) for i in range(4)]
    count = draw(st.integers(min_value=0, max_value=18))
    rows: list[DuplicateRow] = []
    for idx in range(count):
        flow = draw(st.sampled_from([LedgerFlow.EXPENSE, LedgerFlow.INCOME, LedgerFlow.TRANSFER]))
        wallet = draw(st.sampled_from(wallets))
        amount = draw(st.sampled_from([100, 200, 300]))
        if flow == LedgerFlow.TRANSFER:
            to_wallet: UUID | None = draw(st.sampled_from([w for w in wallets if w != wallet]))
            to_amount: int | None = draw(st.sampled_from([100, 200, 300]))
        else:
            to_wallet, to_amount = None, None
        offset = draw(st.integers(min_value=0, max_value=10))
        occurred_on = date(2026, 12, 1) + timedelta(days=offset)
        not_duplicate = draw(st.booleans())
        rows.append(
            _make_row(
                idx + 1,
                flow=flow,
                wallet_id=wallet,
                to_wallet_id=to_wallet,
                amount=amount,
                to_amount=to_amount,
                occurred_on=occurred_on,
                not_duplicate=not_duplicate,
            )
        )
    return rows


@settings(max_examples=120, deadline=None)
@given(rows=_row_list())
def test_find_duplicate_groups_matches_all_pairs_comparison(rows: list[DuplicateRow]) -> None:
    assert find_duplicate_groups(rows) == _brute_force_groups(rows)


# --- the mark & mark_not_duplicates ---------------------------------------------------------


def test_mark_hides_group_and_new_coffee_brings_back_only_near_ones() -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    coffee = make_category("Cà phê")
    days = {
        day: services.create_ledger_entry(
            mode=PRIVATE,
            now=LATER,
            flow=LedgerFlow.EXPENSE,
            wallet_id=cash.pk,
            category_id=coffee.pk,
            amount="45000",
            occurred_on=date(2026, 12, day),
            note="",
        )
        for day in range(21, 26)
    }
    assert _group_ids() == [[days[d].pk for d in (25, 24, 23, 22, 21)]]

    services.mark_not_duplicates([row.pk for row in days.values()], mode=PUBLIC)
    assert _group_ids() == []
    assert duplicates.count_duplicate_groups(mode=PUBLIC) == 0

    # Walk-through 2: coffee of 26/12 brings back only 26, 25, 24, 23 (NOT 22 or 21).
    day26 = services.create_ledger_entry(
        mode=PRIVATE, now=LATER, flow=LedgerFlow.EXPENSE, wallet_id=cash.pk,
        category_id=coffee.pk, amount="45000", occurred_on=date(2026, 12, 26), note="",
    )  # fmt: skip
    assert _group_ids() == [[day26.pk, days[25].pk, days[24].pk, days[23].pk]]


def test_one_marked_and_one_unmarked_are_listed() -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category()
    first = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    second = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    services.mark_not_duplicates([first.pk], mode=PUBLIC)
    assert _group_ids() == [[second.pk, first.pk]]


@pytest.mark.parametrize("send_true", [False, True], ids=["without-key", "with-true"])
@pytest.mark.parametrize(
    "changed_field",
    ["flow", "wallet", "amount", "to_wallet", "to_amount", "occurred_on"],
)
def test_mark_cleared_by_identity_field_change(changed_field: str, send_true: bool) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    bank = make_wallet("Ngân hàng", opened_on=START)
    savings = make_wallet("Tiết kiệm", opened_on=START)
    usd = make_wallet("Ví USD", opened_on=START, currency_id=currency_id("USD"))
    food = make_category("Ăn uống thử")
    salary = make_category("Lương thử", flow=CategoryFlow.INCOME)

    if changed_field in ("to_wallet", "to_amount"):
        entry = transfer(usd, bank, "100.00", to_amount="2540000", occurred_on=date(2026, 12, 5))
    else:
        entry = book(cash, food, "45000", occurred_on=date(2026, 12, 5))
    services.mark_not_duplicates([entry.pk], mode=PUBLIC)
    assert LedgerEntry.objects.get(pk=entry.pk).not_duplicate is True

    changes_by_field: dict[str, dict[str, object]] = {
        "flow": {"flow": LedgerFlow.INCOME, "category": salary.pk},
        "wallet": {"wallet": bank.pk},
        "amount": {"amount": "46000"},
        "to_wallet": {"to_wallet": savings.pk},
        "to_amount": {"to_amount": "2550000"},
        "occurred_on": {"occurred_on": date(2026, 12, 6)},
    }
    changes = dict(changes_by_field[changed_field])
    if send_true:
        changes["not_duplicate"] = True

    services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes=changes)
    assert LedgerEntry.objects.get(pk=entry.pk).not_duplicate is False


def test_mark_kept_by_note_category_same_value_and_cleared_by_unticking() -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    food = make_category("Ăn uống thử")
    coffee = make_category("Cà phê thử")
    entry = book(cash, food, "45000", occurred_on=date(2026, 12, 5))
    services.mark_not_duplicates([entry.pk], mode=PUBLIC)
    assert LedgerEntry.objects.get(pk=entry.pk).not_duplicate is True

    services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"note": "Ghi chú mới"})
    assert LedgerEntry.objects.get(pk=entry.pk).not_duplicate is True

    services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"category": coffee.pk})
    assert LedgerEntry.objects.get(pk=entry.pk).not_duplicate is True

    services.update_ledger_entry(
        entry.pk,
        mode=PUBLIC,
        now=NOW,
        changes={"amount": "45000", "occurred_on": date(2026, 12, 5), "wallet": cash.pk},
    )
    assert LedgerEntry.objects.get(pk=entry.pk).not_duplicate is True

    services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"not_duplicate": False})
    assert LedgerEntry.objects.get(pk=entry.pk).not_duplicate is False


def test_not_duplicate_column_written_only_when_changed_or_sent() -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    cash = make_wallet("Tiền mặt", opened_on=START)
    food = make_category("Ăn uống thử")
    entry = book(cash, food, "30000", occurred_on=date(2026, 12, 5))

    with CaptureQueriesContext(connection) as unchanged_sql:
        services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"amount": "31000"})
    updates = [q["sql"] for q in unchanged_sql if q["sql"].startswith("UPDATE")]
    assert len(updates) == 1
    assert "not_duplicate" not in updates[0]

    with CaptureQueriesContext(connection) as sent_sql:
        services.update_ledger_entry(
            entry.pk, mode=PUBLIC, now=NOW, changes={"not_duplicate": False}
        )
    sent_updates = [q["sql"] for q in sent_sql if q["sql"].startswith("UPDATE")]
    assert len(sent_updates) == 1
    assert "not_duplicate" in sent_updates[0]

    services.mark_not_duplicates([entry.pk], mode=PUBLIC)
    with CaptureQueriesContext(connection) as note_sql:
        services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"note": "Sửa nhẹ"})
    note_updates = [q["sql"] for q in note_sql if q["sql"].startswith("UPDATE")]
    assert len(note_updates) == 1
    assert "not_duplicate" not in note_updates[0]

    with CaptureQueriesContext(connection) as cleared_sql:
        services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"amount": "32000"})
    cleared_updates = [q["sql"] for q in cleared_sql if q["sql"].startswith("UPDATE")]
    assert len(cleared_updates) == 1
    assert "not_duplicate" in cleared_updates[0]


@pytest.mark.parametrize("bad", [None, 1, 0, "true", "yes", []])
def test_non_bool_not_duplicate_is_refused(bad: object) -> None:
    cash = make_wallet(opened_on=START)
    entry = book(cash, make_category(), "45000", occurred_on=date(2026, 12, 5))
    with pytest.raises(services.InvalidLedgerValue):
        services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"not_duplicate": bad})
    with pytest.raises(services.InvalidLedgerValue):
        services.check_ledger_entry(
            mode=PUBLIC,
            now=NOW,
            entry_id=entry.pk,
            values={"amount": "50000", "not_duplicate": bad},
        )


def test_mark_not_duplicates_outbox_idempotency_atomicity_and_closed_wallet() -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    closed_wallet = make_wallet("Ví đóng", opened_on=START)
    cat = make_category()
    first = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    second = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    in_closed = book(closed_wallet, cat, "45000", occurred_on=date(2026, 12, 1))
    services.update_wallet(closed_wallet.pk, mode=PRIVATE, now=NOW, changes={"closed": True})

    # Unknown id: all or none, marks nothing, no outbox rows.
    before = SyncChange.objects.count()
    with pytest.raises(selectors.LedgerEntryNotFound):
        services.mark_not_duplicates([first.pk, new_id()], mode=PUBLIC)
    first.refresh_from_db()
    assert first.not_duplicate is False
    assert SyncChange.objects.count() == before

    # Duplicate id in the same call counts once; one outbox row for each newly marked entry.
    services.mark_not_duplicates([first.pk, first.pk], mode=PUBLIC)
    first.refresh_from_db()
    first_rev = first.rev
    assert first.not_duplicate is True
    assert SyncChange.objects.count() == before + 1

    # Already marked entry writes no outbox row and keeps its rev; new one gets one outbox row.
    services.mark_not_duplicates([first.pk, second.pk], mode=PUBLIC)
    first.refresh_from_db()
    second.refresh_from_db()
    assert first.rev == first_rev
    assert second.not_duplicate is True
    assert SyncChange.objects.count() == before + 2

    # Works in a closed wallet; unticking via update_ledger_entry gives WalletClosed.
    services.mark_not_duplicates([in_closed.pk], mode=PUBLIC)
    in_closed.refresh_from_db()
    assert in_closed.not_duplicate is True
    with pytest.raises(services.WalletClosed):
        services.update_ledger_entry(
            in_closed.pk, mode=PUBLIC, now=NOW, changes={"not_duplicate": False}
        )


def test_trashed_wallet_entries_are_excluded_from_duplicates_and_return_not_found() -> None:
    live = make_wallet("Ví sống", opened_on=START)
    trashed = make_wallet("Ví thùng rác", opened_on=START)
    cat = make_category()
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)

    # Two expenses on the trashed wallet -> neither listed nor counted.
    t_one = receive_ledger_entry(
        flow=LedgerFlow.EXPENSE, wallet=trashed, category=cat, amount=45000,
        occurred_on=date(2026, 12, 1),
    )  # fmt: skip
    receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=trashed,
        category=cat,
        amount=45000,
        occurred_on=date(2026, 12, 1),
    )
    # Live expense + transfer to trashed wallet (same amount) -> transfer is hidden, no pair.
    book(live, cat, "70000", occurred_on=date(2026, 12, 1))
    t_transfer = receive_ledger_entry(
        flow=LedgerFlow.TRANSFER, wallet=live, to_wallet=trashed, amount=70000, to_amount=70000,
        occurred_on=date(2026, 12, 1),
    )  # fmt: skip

    assert _group_ids() == []
    assert duplicates.count_duplicate_groups(mode=PUBLIC) == 0
    for hidden_id in (t_one.pk, t_transfer.pk):
        with pytest.raises(selectors.LedgerEntryNotFound):
            services.mark_not_duplicates([hidden_id], mode=PUBLIC)


def test_delete_ledger_entry_bumps_only_direct_partners_within_three_days() -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    coffee = make_category("Cà phê")
    days = {
        day: services.create_ledger_entry(
            mode=PRIVATE,
            now=LATER,
            flow=LedgerFlow.EXPENSE,
            wallet_id=cash.pk,
            category_id=coffee.pk,
            amount="45000",
            occurred_on=date(2026, 12, day),
            note="",
        )
        for day in range(21, 26)
    }
    before_revs = {day: entry.rev for day, entry in days.items()}
    changes_before = SyncChange.objects.count()

    services.delete_ledger_entry(days[21].pk, mode=PUBLIC)

    assert not LedgerEntry.objects.filter(pk=days[21].pk).exists()
    # Days 22, 23, 24 are <= 3 days from day 21 -> each gets next_rev(rev, kept_duplicate:<id>).
    for day in (22, 23, 24):
        row = LedgerEntry.objects.get(pk=days[day].pk)
        assert row.rev == next_rev(before_revs[day], f"kept_duplicate:{days[21].pk}")
    # Day 25 is 4 days from day 21 (chained only) -> untouched.
    assert LedgerEntry.objects.get(pk=days[25].pk).rev == before_revs[25]
    # 1 tombstone for day 21 + 3 upserts for days 22, 23, 24.
    assert SyncChange.objects.count() == changes_before + 4


def test_delete_ledger_entry_without_partner_bumps_nothing_else() -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category("Cà phê")
    target = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    different_amount = book(cash, cat, "50000", occurred_on=date(2026, 12, 1))
    far_away = book(cash, cat, "45000", occurred_on=date(2026, 12, 5))
    before = SyncChange.objects.count()
    revs = (different_amount.rev, far_away.rev)

    services.delete_ledger_entry(target.pk, mode=PUBLIC)

    assert not LedgerEntry.objects.filter(pk=target.pk).exists()
    different_amount.refresh_from_db()
    far_away.refresh_from_db()
    assert (different_amount.rev, far_away.rev) == revs
    assert SyncChange.objects.count() == before + 1


def test_direct_duplicates_includes_marked_matching_rows_in_one_query() -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category("Cà phê")
    a = book(cash, cat, "45000", occurred_on=date(2026, 12, 1))
    b = book(cash, cat, "45000", occurred_on=date(2026, 12, 2))
    c = book(cash, cat, "45000", occurred_on=date(2026, 12, 3))
    services.mark_not_duplicates([a.pk, b.pk], mode=PUBLIC)
    a.refresh_from_db()

    with CaptureQueriesContext(connection) as queries:
        partners = duplicates.direct_duplicates(a, mode=PUBLIC)
    assert [row.pk for row in partners] == sorted([b.pk, c.pk])
    assert len(queries) == 1


def test_delete_ledger_entry_allowed_when_kept_partners_other_wallet_is_closed() -> None:
    open_wallet = make_wallet("Ngân hàng", opened_on=START)
    closed_wallet = make_wallet("Tiết kiệm", opened_on=START)
    cat = make_category("Chi thử")

    moved = transfer(open_wallet, closed_wallet, "1000000", occurred_on=date(2026, 12, 5))
    chi = book(open_wallet, cat, "1000000", occurred_on=date(2026, 12, 5))
    services.update_wallet(closed_wallet.pk, mode=PRIVATE, now=NOW, changes={"closed": True})
    moved_rev = moved.rev

    # Deleting the transfer itself is refused (its destination wallet is closed); chi untouched.
    chi_rev = chi.rev
    with pytest.raises(services.WalletClosed):
        services.delete_ledger_entry(moved.pk, mode=PUBLIC)
    assert LedgerEntry.objects.get(pk=chi.pk).rev == chi_rev

    # Deleting chi (open wallet) succeeds and bumps the kept transfer despite its closed wallet.
    services.delete_ledger_entry(chi.pk, mode=PUBLIC)
    assert not LedgerEntry.objects.filter(pk=chi.pk).exists()
    assert LedgerEntry.objects.get(pk=moved.pk).rev == next_rev(
        moved_rev, f"kept_duplicate:{chi.pk}"
    )


def test_direct_duplicates_narrows_by_amount_in_sql_and_matches_transfer_receiving_side() -> None:
    from django.db import connection
    from django.test.utils import CaptureQueriesContext

    usd = make_wallet("Ví USD", currency_id=currency_id("USD"), opened_on=START)
    vnd = make_wallet("Ví VND", opened_on=START)
    income_cat = make_category("Thu thử", flow=CategoryFlow.INCOME)
    expense_cat = make_category("Chi thử")

    moved = transfer(usd, vnd, "100.00", to_amount="2540000", occurred_on=date(2026, 12, 5))
    income = book(vnd, income_cat, "2540000", occurred_on=date(2026, 12, 6))
    # Another row in the same 7-day window with a different amount must not be loaded by SQL.
    unrelated = book(vnd, expense_cat, "999000", occurred_on=date(2026, 12, 5))

    def rows_loaded(sql: str) -> int:
        with connection.cursor() as cursor:
            cursor.execute(sql)
            return len(cursor.fetchall())

    with CaptureQueriesContext(connection) as q_income:
        assert duplicates.direct_duplicates(income, mode=PUBLIC) == [moved]
    assert len(q_income) == 1
    assert rows_loaded(q_income[0]["sql"]) == 1

    with CaptureQueriesContext(connection) as q_transfer:
        assert duplicates.direct_duplicates(moved, mode=PUBLIC) == [income]
    assert len(q_transfer) == 1
    assert rows_loaded(q_transfer[0]["sql"]) == 1

    # Both delete directions bump the surviving partner; the unrelated row is untouched.
    moved_rev, unrelated_rev = moved.rev, unrelated.rev
    services.delete_ledger_entry(income.pk, mode=PUBLIC)
    moved.refresh_from_db()
    unrelated.refresh_from_db()
    assert moved.rev == next_rev(moved_rev, f"kept_duplicate:{income.pk}")
    assert unrelated.rev == unrelated_rev

    income_again = book(vnd, income_cat, "2540000", occurred_on=date(2026, 12, 6))
    income_again_rev = income_again.rev
    services.delete_ledger_entry(moved.pk, mode=PUBLIC)
    income_again.refresh_from_db()
    unrelated.refresh_from_db()
    assert income_again.rev == next_rev(income_again_rev, f"kept_duplicate:{moved.pk}")
    assert unrelated.rev == unrelated_rev
