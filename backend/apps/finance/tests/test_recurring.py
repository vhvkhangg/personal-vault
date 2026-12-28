"""Unit, constraint, selector, look-alike and service tests for repeats."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import IntegrityError, connection, transaction
from django.test.utils import CaptureQueriesContext

from apps.finance import checks, duplicates, recurring, selectors, services, sync_checks
from apps.finance.models import (
    AMOUNT_LIMIT_MESSAGE,
    LEDGER_AMOUNT_MESSAGE,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    Recurring,
    RecurringTurn,
    RepeatUnit,
    TurnState,
    Wallet,
)
from apps.finance.tests.factories import (
    NOW,
    PRIVATE,
    PUBLIC,
    book,
    currency_id,
    make_category,
    make_wallet,
    receive_recurring,
    transfer,
    uuid7_at,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import made_at
from shared.money import AMOUNT_LIMIT
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db

START = date(2025, 1, 1)
TODAY = date(2026, 12, 13)  # local date in Vietnam for NOW (2026-12-12 18:00 UTC)


def _at(day: date, hour: int = 2) -> datetime:
    """UTC timestamp whose Vietnam local date (UTC+7) is `day`."""
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC)


def _make_repeat(
    *,
    name: str = "Tiền nhà",
    flow: LedgerFlow = LedgerFlow.EXPENSE,
    wallet: Wallet | None = None,
    to_wallet: Wallet | None = None,
    category: Category | None = None,
    amount: str | None = "4000000",
    unit: RepeatUnit = RepeatUnit.MONTH,
    every: int = 1,
    first_on: date = date(2026, 12, 13),
    last_on: date | None = None,
    now: datetime = NOW,
) -> Recurring:
    if wallet is None:
        wallet = make_wallet("Ngân hàng A", opened_on=START)
    if flow is not LedgerFlow.TRANSFER and category is None:
        category = make_category("Nhà ở", flow=CategoryFlow(flow.value))
    return services.create_recurring(
        mode=PUBLIC,
        now=now,
        name=name,
        flow=flow,
        wallet_id=wallet.pk,
        to_wallet_id=to_wallet.pk if to_wallet is not None else None,
        category_id=category.pk if category is not None else None,
        amount=amount,
        unit=unit,
        every=every,
        first_on=first_on,
        last_on=last_on,
    )


# --- Database constraints: every constraint has an IntegrityError test ---------------------


def test_recurring_database_constraints_reject_invalid_rows() -> None:
    vnd = currency_id("VND")
    w1 = make_wallet("Ví A", opened_on=START, currency_id=vnd)
    w2 = make_wallet("Ví B", opened_on=START, currency_id=vnd)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)

    def _base(**overrides: object) -> dict[str, object]:
        return {
            "name": "Tiền nhà",
            "flow": LedgerFlow.EXPENSE,
            "wallet": w1,
            "category": exp,
            "to_wallet": None,
            "amount": 100_000,
            "unit": RepeatUnit.MONTH,
            "every": 1,
            "first_on": date(2026, 1, 5),
            "last_on": None,
            "remind_from": date(2026, 1, 1),
            **overrides,
        }

    bad_cases = [
        # finance_recurring_category
        _base(flow=LedgerFlow.EXPENSE, category=None),
        _base(flow=LedgerFlow.TRANSFER, category=exp, to_wallet=w2),
        # finance_recurring_transfer
        _base(flow=LedgerFlow.TRANSFER, category=None, to_wallet=None),
        _base(flow=LedgerFlow.EXPENSE, category=exp, to_wallet=w2),
        # finance_recurring_distinct_wallets
        _base(flow=LedgerFlow.TRANSFER, category=None, to_wallet=w1),
        # finance_recurring_amount_positive
        _base(amount=0),
        _base(amount=-100),
        # finance_recurring_amount_limit
        _base(amount=AMOUNT_LIMIT),
        # finance_recurring_every_range
        _base(every=0),
        _base(every=13),
        # finance_recurring_last_on_order
        _base(first_on=date(2026, 5, 5), last_on=date(2026, 5, 4)),
        # finance_recurring_first_on_range
        _base(first_on=date(1899, 12, 31)),
        _base(first_on=date(2101, 1, 1)),
        # finance_recurring_last_on_range
        _base(last_on=date(2101, 1, 1)),
        # finance_recurring_remind_from_range
        _base(remind_from=date(1899, 12, 31)),
        _base(remind_from=date(2101, 1, 1)),
    ]
    for kwargs in bad_cases:
        with pytest.raises(IntegrityError), transaction.atomic():
            Recurring.objects.create(**kwargs)

    # Null amount is valid.
    row = Recurring.objects.create(**_base(amount=None))
    assert row.amount is None


def test_recurring_turn_database_constraints_reject_invalid_rows() -> None:
    w = make_wallet("Ví A", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    repeat = _make_repeat(wallet=w, category=exp)
    entry = book(w, exp, "45000", occurred_on=TODAY)

    # Recorded without an entry is valid (the transaction was deleted).
    recorded_no_entry = RecurringTurn.objects.create(
        recurring=repeat,
        due_on=date(2026, 11, 13),
        state=TurnState.RECORDED,
        entry=None,
    )
    assert recorded_no_entry.entry is None

    # finance_turn_unique_due
    with pytest.raises(IntegrityError), transaction.atomic():
        RecurringTurn.objects.create(
            recurring=repeat, due_on=date(2026, 11, 13), state=TurnState.SKIPPED
        )

    # finance_turn_entry_only_recorded
    for state in (TurnState.OPEN, TurnState.SKIPPED):
        with pytest.raises(IntegrityError), transaction.atomic():
            RecurringTurn.objects.create(
                recurring=repeat, due_on=date(2026, 10, 13), state=state, entry=entry
            )

    # finance_turn_due_on_range
    for bad_day in (date(1899, 12, 31), date(2101, 1, 1)):
        with pytest.raises(IntegrityError), transaction.atomic():
            RecurringTurn.objects.create(recurring=repeat, due_on=bad_day, state=TurnState.SKIPPED)


# --- Due and coming rows -------------------------------------------------------------------


def test_due_rules_past_first_day_today_absence_end_date_and_limit() -> None:
    w = make_wallet("Ví A", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)

    # Added today (2026-12-13) with first_on a year ago on the 10th -> no old ones yet.
    old_first = _make_repeat(
        name="Internet",
        wallet=w,
        category=exp,
        first_on=date(2025, 12, 10),
        now=NOW,
    )
    assert recurring.review_rows(mode=PUBLIC, today=TODAY).rows == ()
    assert recurring.review_rows(mode=PUBLIC, today=TODAY).total == 0

    # Added today with first_on a year ago on the 13th -> today itself is due, no older ones.
    same_day = _make_repeat(
        name="Tiền nhà",
        wallet=w,
        category=exp,
        first_on=date(2025, 12, 13),
        now=NOW,
    )
    found = recurring.review_rows(mode=PUBLIC, today=TODAY)
    assert [(r.recurring.pk, r.due_on) for r in found.rows] == [(same_day.pk, TODAY)]
    assert found.total == 1

    # 5 months away without opening the app gives 5 rows for same_day (Dec, Jan, Feb, Mar, Apr).
    five_months = date(2027, 4, 13)
    rows_for_same = [
        r.due_on
        for r in recurring.review_rows(mode=PUBLIC, today=five_months).rows
        if r.recurring.pk == same_day.pk
    ]
    assert rows_for_same == [
        date(2026, 12, 13),
        date(2027, 1, 13),
        date(2027, 2, 13),
        date(2027, 3, 13),
        date(2027, 4, 13),
    ]

    # End day passed: only days up to last_on wait.
    ended = _make_repeat(
        name="Trả góp",
        wallet=w,
        category=exp,
        first_on=date(2026, 12, 13),
        last_on=date(2027, 1, 13),
        now=NOW,
    )
    ended_days = [
        r.due_on
        for r in recurring.review_rows(mode=PUBLIC, today=five_months).rows
        if r.recurring.pk == ended.pk
    ]
    assert ended_days == [date(2026, 12, 13), date(2027, 1, 13)]

    # Ordering: oldest first, then Vietnamese name.
    all_rows = recurring.review_rows(mode=PUBLIC, today=date(2027, 1, 15)).rows
    assert [(r.due_on, r.recurring.name) for r in all_rows] == [
        (date(2026, 12, 13), "Tiền nhà"),
        (date(2026, 12, 13), "Trả góp"),
        (date(2027, 1, 10), "Internet"),
        (date(2027, 1, 13), "Tiền nhà"),
        (date(2027, 1, 13), "Trả góp"),
    ]
    assert old_first.pk != same_day.pk


def test_more_than_100_rows_and_101_on_closed_wallet_all_skippable() -> None:
    w = make_wallet("Ví đóng", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    repeat = _make_repeat(
        name="Mỗi tuần",
        wallet=w,
        category=exp,
        unit=RepeatUnit.WEEK,
        every=1,
        first_on=date(2026, 1, 1),
        now=_at(date(2026, 1, 1)),
    )
    # 101 weeks from 2026-01-01: day 0 .. day 100 -> 2026-01-01 + 700 days = 2027-12-02.
    day_101 = date(2026, 1, 1) + timedelta(days=7 * 100)
    services.update_wallet(w.pk, mode=PUBLIC, now=_at(day_101), changes={"closed": True})

    listed = recurring.review_rows(mode=PUBLIC, today=day_101, limit=100)
    assert listed.total == 101
    assert len(listed.rows) == 100
    assert listed.rows[0].due_on == date(2026, 1, 1)

    # All 101 rows can be skipped even though the wallet is closed.
    skipped = 0
    while True:
        page = recurring.review_rows(mode=PUBLIC, today=day_101, limit=100)
        if not page.rows:
            break
        for row in page.rows:
            services.skip_turn(row.recurring.pk, row.due_on, mode=PUBLIC, now=_at(day_101))
            skipped += 1
    assert skipped == 101
    assert recurring.review_rows(mode=PUBLIC, today=day_101).total == 0
    assert RecurringTurn.objects.filter(recurring=repeat, state=TurnState.SKIPPED).count() == 101


def test_coming_rows_next_7_days_not_today_not_8th() -> None:
    w = make_wallet("Ví A", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    r_today = _make_repeat(name="Hôm nay", wallet=w, category=exp, first_on=TODAY, now=NOW)
    r_tomorrow = _make_repeat(
        name="Ngày mai", wallet=w, category=exp, first_on=TODAY + timedelta(days=1), now=NOW
    )
    r_seventh = _make_repeat(
        name="Ngày 7", wallet=w, category=exp, first_on=TODAY + timedelta(days=7), now=NOW
    )
    _make_repeat(name="Ngày 8", wallet=w, category=exp, first_on=TODAY + timedelta(days=8), now=NOW)

    coming = recurring.coming_rows(mode=PUBLIC, today=TODAY)
    assert [(row.recurring.pk, row.due_on) for row in coming] == [
        (r_tomorrow.pk, TODAY + timedelta(days=1)),
        (r_seventh.pk, TODAY + timedelta(days=7)),
    ]
    assert r_today.pk not in {row.recurring.pk for row in coming}


def test_changed_schedule_restarts_today_and_keeps_settled_while_amount_edit_keeps_waiting() -> (
    None
):
    w = make_wallet("Ví A", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    repeat = _make_repeat(
        name="Tiền nhà",
        wallet=w,
        category=exp,
        amount="4000000",
        first_on=date(2026, 10, 5),
        now=_at(date(2026, 10, 1)),
    )
    # Settle Oct 5; Nov 5 and Dec 5 still wait on 2026-12-13.
    services.skip_turn(repeat.pk, date(2026, 10, 5), mode=PUBLIC, now=_at(date(2026, 10, 6)))
    assert [r.due_on for r in recurring.review_rows(mode=PUBLIC, today=TODAY).rows] == [
        date(2026, 11, 5),
        date(2026, 12, 5),
    ]

    # Changing amount holds for waiting rows and does NOT reset remind_from.
    services.update_recurring(repeat.pk, mode=PUBLIC, now=NOW, changes={"amount": "4500000"})
    rows = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    assert [r.due_on for r in rows] == [date(2026, 11, 5), date(2026, 12, 5)]
    assert all(r.recurring.amount == 4_500_000 for r in rows)

    # Changing first_on sets remind_from to today (2026-12-13): old unsettled rows vanish,
    # while Oct 5 stays settled in history.
    services.update_recurring(
        repeat.pk, mode=PUBLIC, now=NOW, changes={"first_on": date(2026, 10, 13)}
    )
    repeat.refresh_from_db()
    assert repeat.remind_from == TODAY
    assert [r.due_on for r in recurring.review_rows(mode=PUBLIC, today=TODAY).rows] == [TODAY]
    history = recurring.recurring_turns(repeat, mode=PUBLIC, today=TODAY, limit=None)
    assert [(item.due_on, item.state) for item in history.rows] == [
        (TODAY, TurnState.OPEN),
        (date(2026, 10, 5), TurnState.SKIPPED),
    ]


def test_trashed_wallet_hides_repeat_everywhere() -> None:
    w = make_wallet("Ví rác", opened_on=START)
    w2 = make_wallet("Ví nhận", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    vault.trash_entry(w.pk, mode=PUBLIC, now=NOW)
    r_exp = receive_recurring(wallet=w, category=exp, first_on=TODAY)
    r_tr = receive_recurring(
        name="Chuyển ví",
        flow=LedgerFlow.TRANSFER,
        wallet=w2,
        to_wallet=w,
        amount=100_000,
        first_on=TODAY + timedelta(days=2),
    )

    assert recurring.list_recurring(mode=PUBLIC) == []
    assert recurring.review_rows(mode=PUBLIC, today=TODAY).rows == ()
    assert recurring.coming_rows(mode=PUBLIC, today=TODAY) == ()
    with pytest.raises(recurring.RecurringNotFound):
        recurring.get_recurring(r_exp.pk, mode=PUBLIC)
    with pytest.raises(recurring.RecurringNotFound):
        recurring.get_recurring(r_tr.pk, mode=PUBLIC)


# --- Look-alikes & double-claimed transaction ----------------------------------------------


def test_look_alikes_rules_near_misses_transfer_and_one_query() -> None:
    w1 = make_wallet("Ngân hàng A", opened_on=START)
    w2 = make_wallet("Ví B", opened_on=START)
    cat_rent = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    cat_elec = make_category("Điện nước", flow=CategoryFlow.EXPENSE)
    cat_inc = make_category("Lương", flow=CategoryFlow.INCOME)

    # Repeat with amount: 3 days matches, 4 days does not; wrong amount/wallet/type ignored.
    r_rent = _make_repeat(
        name="Tiền nhà",
        wallet=w1,
        category=cat_rent,
        amount="4000000",
        first_on=date(2026, 12, 10),
        now=_at(date(2026, 12, 1)),
    )
    # Near misses:
    book(w1, cat_rent, "4000000", occurred_on=date(2026, 12, 6))  # 4 days away
    book(w1, cat_rent, "4000001", occurred_on=date(2026, 12, 10))  # other amount
    book(w2, cat_rent, "4000000", occurred_on=date(2026, 12, 10))  # other wallet
    book(w1, cat_inc, "4000000", occurred_on=date(2026, 12, 10))  # other type
    assert recurring.review_rows(mode=PUBLIC, today=TODAY).rows[0].look_alike is None

    # Exact 3-day boundary matches (and even with another category when amount matches).
    match_3d = book(w1, cat_elec, "4000000", occurred_on=date(2026, 12, 7))
    row = recurring.review_rows(mode=PUBLIC, today=TODAY).rows[0]
    assert row.look_alike is not None
    assert row.look_alike.pk == match_3d.pk

    # Closer transaction (1 day) beats 3-day one.
    match_1d = book(w1, cat_rent, "4000000", occurred_on=date(2026, 12, 11))
    row = recurring.review_rows(mode=PUBLIC, today=TODAY).rows[0]
    assert row.look_alike is not None
    assert row.look_alike.pk == match_1d.pk

    # Already taken: offered to nobody else.
    services.take_turn(r_rent.pk, date(2026, 12, 10), entry_id=match_1d.pk, mode=PUBLIC, now=NOW)

    # Repeat without amount: matches same category only.
    r_elec = _make_repeat(
        name="Tiền điện",
        wallet=w1,
        category=cat_elec,
        amount=None,
        first_on=date(2026, 12, 10),
        now=_at(date(2026, 12, 1)),
    )
    book(w1, cat_rent, "612000", occurred_on=date(2026, 12, 10))  # wrong category
    elec_entry = book(w1, cat_elec, "612000", occurred_on=date(2026, 12, 10))

    # Transfer repeat: matches same direction & amount.
    r_tr = _make_repeat(
        name="Nạp ví B",
        flow=LedgerFlow.TRANSFER,
        wallet=w1,
        to_wallet=w2,
        amount="500000",
        first_on=date(2026, 12, 10),
        now=_at(date(2026, 12, 1)),
    )
    transfer(w2, w1, "500000", occurred_on=date(2026, 12, 10))  # opposite direction
    tr_entry = transfer(w1, w2, "500000", occurred_on=date(2026, 12, 9))

    rows = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    by_repeat = {row.recurring.pk: row.look_alike for row in rows}
    elec_match = by_repeat[r_elec.pk]
    tr_match = by_repeat[r_tr.pk]
    assert elec_match is not None
    assert elec_match.pk == elec_entry.pk
    assert tr_match is not None
    assert tr_match.pk == tr_entry.pk

    with CaptureQueriesContext(connection) as ctx_two:
        two = recurring.review_rows(mode=PUBLIC, today=TODAY)
    assert len(two.rows) == 2

    # One query for all rows in look_alikes: query count stays constant with 2 vs 10 rows.
    for i in range(8):
        _make_repeat(
            name=f"Khoản {i}",
            wallet=w1,
            category=cat_rent,
            amount=str(100_000 + i),
            first_on=date(2026, 12, 10),
            now=_at(date(2026, 12, 1)),
        )
    with CaptureQueriesContext(connection) as ctx_ten:
        many = recurring.review_rows(mode=PUBLIC, today=TODAY)
    assert len(many.rows) == 10
    assert len(ctx_ten) == len(ctx_two)
    with CaptureQueriesContext(connection) as ctx_look:
        recurring.look_alikes(
            [(row.recurring, row.due_on, row.turn) for row in many.rows],
            taken=set(),
            mode=PUBLIC,
        )
    assert len(ctx_look) == 1


def test_look_alikes_one_transaction_offered_to_nearest_row_only() -> None:
    w = make_wallet("Ví A", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    # Weekly repeat: due Dec 1 and Dec 8.
    repeat = _make_repeat(
        name="Ăn trưa",
        wallet=w,
        category=exp,
        amount="50000",
        unit=RepeatUnit.WEEK,
        every=1,
        first_on=date(2026, 12, 1),
        now=_at(date(2026, 12, 1)),
    )
    # Second repeat on Dec 5; transaction on Dec 4 is 3 days from Dec 1 and 1 day from Dec 5.
    r2 = _make_repeat(
        name="Cà phê",
        wallet=w,
        category=exp,
        amount="50000",
        first_on=date(2026, 12, 5),
        now=_at(date(2026, 12, 1)),
    )
    entry = book(w, exp, "50000", occurred_on=date(2026, 12, 4))

    rows = recurring.review_rows(mode=PUBLIC, today=date(2026, 12, 10)).rows
    offers = {(r.recurring.pk, r.due_on): (r.look_alike.pk if r.look_alike else None) for r in rows}
    assert offers[(repeat.pk, date(2026, 12, 1))] is None
    assert offers[(r2.pk, date(2026, 12, 5))] == entry.pk
    assert offers[(repeat.pk, date(2026, 12, 8))] is None


def test_two_repeats_naming_one_transaction_older_day_or_smaller_id_keeps_it() -> None:
    w = make_wallet("Ví A", opened_on=START)
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    r1 = _make_repeat(name="Khoản 1", wallet=w, category=exp, first_on=date(2026, 12, 5), now=NOW)
    r2 = _make_repeat(name="Khoản 2", wallet=w, category=exp, first_on=date(2026, 12, 6), now=NOW)
    entry = book(w, exp, "4000000", occurred_on=date(2026, 12, 5))

    # Simulate sync bringing two recorded turns pointing at the same entry on different days.
    t1 = RecurringTurn.objects.create(
        id=recurring.turn_id(r1.pk, date(2026, 12, 5)),
        recurring=r1,
        due_on=date(2026, 12, 5),
        state=TurnState.RECORDED,
        entry=entry,
    )
    t2 = RecurringTurn.objects.create(
        id=recurring.turn_id(r2.pk, date(2026, 12, 6)),
        recurring=r2,
        due_on=date(2026, 12, 6),
        state=TurnState.RECORDED,
        entry=entry,
    )
    # Older day (Dec 5) stays settled; Dec 6 waits again and can be skipped/recorded!
    waiting = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    assert [(row.recurring.pk, row.due_on) for row in waiting] == [(r2.pk, date(2026, 12, 6))]
    assert waiting[0].look_alike is None  # entry is already claimed by t1
    with pytest.raises(services.TurnChangedMeanwhile):
        services.reopen_turn(r2.pk, date(2026, 12, 6), mode=PUBLIC, now=NOW)
    services.skip_turn(r2.pk, date(2026, 12, 6), mode=PUBLIC, now=NOW)
    t2.refresh_from_db()
    assert (t2.state, t2.entry_id) == (TurnState.SKIPPED, None)

    # Same day: smaller turn pk keeps the entry, larger pk waits again.
    t2.delete()
    t1.delete()
    r3 = _make_repeat(name="Khoản 3", wallet=w, category=exp, first_on=date(2026, 12, 5), now=NOW)
    t_a = RecurringTurn.objects.create(
        id=recurring.turn_id(r1.pk, date(2026, 12, 5)),
        recurring=r1,
        due_on=date(2026, 12, 5),
        state=TurnState.RECORDED,
        entry=entry,
    )
    t_b = RecurringTurn.objects.create(
        id=recurring.turn_id(r3.pk, date(2026, 12, 5)),
        recurring=r3,
        due_on=date(2026, 12, 5),
        state=TurnState.RECORDED,
        entry=entry,
    )
    winner, loser = (t_a, t_b) if t_a.pk < t_b.pk else (t_b, t_a)
    waiting_same = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    assert [(row.recurring.pk, row.due_on) for row in waiting_same] == [
        (loser.recurring_id, date(2026, 12, 5))
    ]
    assert winner.recurring_id != loser.recurring_id

    # Once the entry is deleted, both count as settled (known limit in spec).
    services.delete_ledger_entry(entry.pk, mode=PUBLIC)
    assert recurring.review_rows(mode=PUBLIC, today=TODAY).rows == ()


# --- Field validation & no-op updates ------------------------------------------------------


def test_recurring_field_validation_create_and_update() -> None:
    vnd, usd = currency_id("VND"), currency_id("USD")
    w_vnd = make_wallet("Ví VND", opened_on=START, currency_id=vnd)
    w_vnd2 = make_wallet("Ví VND 2", opened_on=START, currency_id=vnd)
    w_usd = make_wallet("Ví USD", opened_on=START, currency_id=usd)
    w_closed = make_wallet("Ví đóng", opened_on=START, currency_id=vnd)
    services.update_wallet(w_closed.pk, mode=PUBLIC, now=NOW, changes={"closed": True})
    exp = make_category("Chi thử", flow=CategoryFlow.EXPENSE)

    # Empty, punctuation-only, or too-long name.
    for bad_name in ("", "   ", "!!!", "a" * 201):
        with pytest.raises(services.InvalidRecurringName) as name_exc:
            _make_repeat(name=bad_name, wallet=w_vnd, category=exp)
        assert name_exc.value.public_message == "Tên cần có chữ hoặc số, tối đa 200 ký tự."

    # every 0 and 13.
    for bad_every in (0, 13):
        with pytest.raises(services.InvalidRecurringEvery) as every_exc:
            _make_repeat(wallet=w_vnd, category=exp, every=bad_every)
        assert every_exc.value.public_message == "Cách mấy kỳ là số từ 1 đến 12."

    # last_on before first_on.
    with pytest.raises(services.RecurringLastBeforeFirst) as last_exc:
        _make_repeat(
            wallet=w_vnd, category=exp, first_on=date(2026, 5, 5), last_on=date(2026, 5, 4)
        )
    assert last_exc.value.public_message == "Ngày cuối không được trước ngày đầu tiên."

    # Transfer to same wallet.
    with pytest.raises(services.InvalidRecurringTransfer):
        _make_repeat(
            flow=LedgerFlow.TRANSFER, wallet=w_vnd, to_wallet=w_vnd, category=None, amount="100000"
        )

    # Transfer to another currency.
    with pytest.raises(services.RecurringTransferCurrency) as cur_exc:
        _make_repeat(
            flow=LedgerFlow.TRANSFER, wallet=w_vnd, to_wallet=w_usd, category=None, amount="100000"
        )
    assert cur_exc.value.public_message == "Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ."

    # Closed wallet refused on create.
    with pytest.raises(services.WalletClosed):
        _make_repeat(wallet=w_closed, category=exp)

    assert Recurring.objects.count() == 0

    # Valid repeat; test update rules including currency change and no-op save.
    repeat = _make_repeat(wallet=w_vnd, category=exp, amount="4000000")
    rev_before = repeat.rev
    changes_before = SyncChange.objects.count()

    # No-op update writes nothing.
    services.update_recurring(
        repeat.pk, mode=PUBLIC, now=NOW, changes={"name": "Tiền nhà", "amount": "4000000"}
    )
    repeat.refresh_from_db()
    assert repeat.rev == rev_before
    assert SyncChange.objects.count() == changes_before

    # Moving to a wallet in another currency without supplying amount -> LedgerAmountNeeded.
    with pytest.raises(services.LedgerAmountNeeded):
        services.update_recurring(repeat.pk, mode=PUBLIC, now=NOW, changes={"wallet": w_usd.pk})

    # Moving to another currency WITH a valid USD amount works.
    services.update_recurring(
        repeat.pk, mode=PUBLIC, now=NOW, changes={"wallet": w_usd.pk, "amount": "12.50"}
    )
    repeat.refresh_from_db()
    assert (repeat.wallet_id, repeat.amount) == (w_usd.pk, 1250)

    # Moving to a closed wallet is refused; switching away from a closed wallet is allowed.
    with pytest.raises(services.WalletClosed):
        services.update_recurring(
            repeat.pk, mode=PUBLIC, now=NOW, changes={"wallet": w_closed.pk, "amount": "100000"}
        )
    services.update_wallet(w_usd.pk, mode=PUBLIC, now=NOW, changes={"closed": True})
    services.update_recurring(
        repeat.pk, mode=PUBLIC, now=NOW, changes={"wallet": w_vnd2.pk, "amount": "300000"}
    )
    repeat.refresh_from_db()
    assert (repeat.wallet_id, repeat.amount) == (w_vnd2.pk, 300_000)


# --- Turn actions, source, wallet checks, category & wallet delete -------------------------


def test_turn_actions_validation_reopen_and_source_permanence() -> None:
    w1 = make_wallet("Ngân hàng A", opened_on=date(2026, 12, 10))
    w2 = make_wallet("Ví mặt", opened_on=START)
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)

    # Repeat with no amount.
    r_elec = _make_repeat(
        name="Tiền điện",
        wallet=w1,
        category=exp,
        amount=None,
        first_on=TODAY,
        now=NOW,
    )
    for bad in ("", "0", "-1", "abc"):
        with pytest.raises(services.InvalidLedgerAmount) as amt_exc:
            services.record_turn(r_elec.pk, TODAY, mode=PUBLIC, now=NOW, values={"amount": bad})
        assert amt_exc.value.public_message == LEDGER_AMOUNT_MESSAGE
    with pytest.raises(services.FinanceAmountOutOfRange) as range_exc:
        services.record_turn(
            r_elec.pk, TODAY, mode=PUBLIC, now=NOW, values={"amount": str(AMOUNT_LIMIT)}
        )
    assert range_exc.value.public_message == AMOUNT_LIMIT_MESSAGE

    # Tomorrow and off-schedule days refused.
    with pytest.raises(services.TurnChangedMeanwhile):
        services.record_turn(
            r_elec.pk, TODAY + timedelta(days=1), mode=PUBLIC, now=NOW, values={"amount": "100000"}
        )
    with pytest.raises(services.TurnChangedMeanwhile):
        services.skip_turn(r_elec.pk, TODAY - timedelta(days=1), mode=PUBLIC, now=NOW)
    assert LedgerEntry.objects.count() == 0

    # Record once -> succeeds with source=repeat; twice -> refused; skip after -> refused.
    turn = services.record_turn(r_elec.pk, TODAY, mode=PUBLIC, now=NOW, values={"amount": "612000"})
    assert turn.state == TurnState.RECORDED
    assert turn.entry is not None
    assert turn.entry.source == LedgerSource.REPEAT
    assert turn.entry.amount == 612_000
    assert turn.entry.occurred_on == TODAY
    assert turn.entry.note == "Tiền điện"

    with pytest.raises(services.TurnChangedMeanwhile):
        services.record_turn(r_elec.pk, TODAY, mode=PUBLIC, now=NOW, values={"amount": "612000"})
    with pytest.raises(services.TurnChangedMeanwhile):
        services.skip_turn(r_elec.pk, TODAY, mode=PUBLIC, now=NOW)

    # Source stays REPEAT through edit.
    edited = services.update_ledger_entry(
        turn.entry.pk, mode=PUBLIC, now=NOW, changes={"amount": "615000"}
    )
    assert edited.source == LedgerSource.REPEAT
    with pytest.raises(services.InvalidLedgerValue):
        services.update_ledger_entry(
            turn.entry.pk, mode=PUBLIC, now=NOW, changes={"source": LedgerSource.MANUAL}
        )

    # Reopen with transaction still there: entry cleared, transaction offered as look-alike!
    reopened = services.reopen_turn(r_elec.pk, TODAY, mode=PUBLIC, now=NOW)
    assert (reopened.state, reopened.entry_id) == (TurnState.OPEN, None)
    with pytest.raises(services.TurnChangedMeanwhile):
        services.reopen_turn(r_elec.pk, TODAY, mode=PUBLIC, now=NOW)
    waiting = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    assert len(waiting) == 1
    assert waiting[0].look_alike is not None
    assert waiting[0].look_alike.pk == edited.pk

    # Re-record via "Sửa rồi ghi" with another day, wallet and amount.
    turn2 = services.record_turn(
        r_elec.pk,
        TODAY,
        mode=PUBLIC,
        now=NOW,
        values={"wallet": w2.pk, "occurred_on": date(2026, 12, 11), "amount": "620000"},
    )
    assert turn2.entry is not None
    assert (
        turn2.entry.wallet_id,
        turn2.entry.occurred_on,
        turn2.entry.amount,
        turn2.entry.source,
    ) == (w2.pk, date(2026, 12, 11), 620_000, LedgerSource.REPEAT)

    # Deleting the transaction keeps the day settled; reopen brings it back.
    services.delete_ledger_entry(turn2.entry.pk, mode=PUBLIC)
    turn2.refresh_from_db()
    assert (turn2.state, turn2.entry_id) == (TurnState.RECORDED, None)
    assert recurring.review_rows(mode=PUBLIC, today=TODAY).rows == ()
    services.reopen_turn(r_elec.pk, TODAY, mode=PUBLIC, now=NOW)
    assert len(recurring.review_rows(mode=PUBLIC, today=TODAY).rows) == 1

    # Take an existing manual transaction -> its source stays MANUAL.
    r_manual = _make_repeat(
        name="Gắn tay", wallet=w1, category=exp, amount="600000", first_on=TODAY, now=NOW
    )
    manual = book(w1, exp, "600000", occurred_on=TODAY)
    assert manual.source == LedgerSource.MANUAL
    services.take_turn(r_manual.pk, TODAY, entry_id=manual.pk, mode=PUBLIC, now=NOW)
    manual.refresh_from_db()
    assert manual.source == LedgerSource.MANUAL

    # Source is not part of duplicate rules: manual + repeat match as possible duplicates.
    dup_manual = book(w1, exp, "615000", occurred_on=TODAY)
    assert dup_manual.source == LedgerSource.MANUAL
    assert edited.source == LedgerSource.REPEAT
    groups = duplicates.duplicate_groups(mode=PUBLIC).groups
    assert any({e.pk for e in g} == {edited.pk, dup_manual.pk} for g in groups)

    # Deleting repeat keeps its repeat transactions and their source.
    services.delete_recurring(r_elec.pk, mode=PUBLIC)
    edited.refresh_from_db()
    assert edited.source == LedgerSource.REPEAT


def test_record_turn_closed_wallet_and_before_wallet_start_and_reopen_off_schedule() -> None:
    w = make_wallet("Ví A", opened_on=date(2026, 12, 10))
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)

    # Before wallet's start -> LedgerBeforeWalletStart on record, but skip works.
    r_early = _make_repeat(
        name="Sớm",
        wallet=w,
        category=exp,
        amount="100000",
        first_on=date(2026, 12, 5),
        now=_at(date(2026, 12, 1)),
    )
    with pytest.raises(services.LedgerBeforeWalletStart):
        services.record_turn(r_early.pk, date(2026, 12, 5), mode=PUBLIC, now=NOW)
    services.skip_turn(r_early.pk, date(2026, 12, 5), mode=PUBLIC, now=NOW)

    # Change schedule so Dec 5 is no longer on the schedule, then reopen Dec 5 -> waits again!
    services.update_recurring(
        r_early.pk, mode=PUBLIC, now=NOW, changes={"first_on": date(2026, 12, 13)}
    )
    services.reopen_turn(r_early.pk, date(2026, 12, 5), mode=PUBLIC, now=NOW)
    assert [r.due_on for r in recurring.review_rows(mode=PUBLIC, today=TODAY).rows] == [
        date(2026, 12, 5),
        TODAY,
    ]

    # Closed wallet -> RecurringWalletClosed with exact spec text.
    services.update_wallet(w.pk, mode=PUBLIC, now=NOW, changes={"closed": True})
    with pytest.raises(services.RecurringWalletClosed) as exc:
        services.record_turn(r_early.pk, TODAY, mode=PUBLIC, now=NOW)
    assert (
        exc.value.public_message
        == "Ví đã đóng: sửa khoản lặp lại để chọn ví khác, hoặc xóa khoản đó."
    )


def test_wallet_check_at_noon_and_record_turn_in_evening_still_match() -> None:
    from django.utils import timezone

    from apps.finance.models import WalletCheck

    now = timezone.now()
    check_time = now - timedelta(seconds=5)
    today = timezone.localdate(check_time)
    yesterday = check_time - timedelta(days=1)
    w = make_wallet(
        "Ngân hàng A", opened_on=date(2020, 1, 1), opening_balance="5000000", now=yesterday
    )
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    repeat = _make_repeat(
        name="Tiền nhà",
        wallet=w,
        category=exp,
        amount="4000000",
        first_on=today,
        now=yesterday,
    )
    older_repeat_id = uuid7_at(yesterday, seq=1)
    Recurring.objects.filter(pk=repeat.pk).update(id=older_repeat_id)
    repeat = Recurring.objects.get(pk=older_repeat_id)

    # Wallet check strictly newer than repeat and strictly older than the entry new_id() creates.
    check = services.create_wallet_check(
        w.pk, mode=PUBLIC, now=now, balance="5000000", checked_on=today
    )
    check_id = uuid7_at(check_time, seq=1)
    WalletCheck.objects.filter(pk=check.pk).update(id=check_id)

    turn = services.record_turn(repeat.pk, today, mode=PUBLIC, now=now)
    assert turn.entry is not None
    assert repeat.pk < check_id < turn.entry.pk
    repeat_at, check_at, entry_at = made_at(repeat.pk), made_at(check_id), made_at(turn.entry.pk)
    assert repeat_at is not None
    assert check_at is not None
    assert entry_at is not None
    assert repeat_at < check_at < entry_at
    detail = checks.check_detail(check_id, mode=PUBLIC, wallet_id=w.pk)
    assert detail.result.state is checks.CheckState.MATCHED
    assert [entry.pk for entry in detail.entries] == [turn.entry.pk]


def test_wallet_with_repeats_and_category_in_repeat_are_protected() -> None:
    from apps.fiction.models import FictionFormat
    from apps.fiction.services import create_fiction
    from apps.vault.models import NameLanguage

    assert services.WalletHasRepeats.public_message == (
        "Ví đang dùng cho khoản lặp lại nên không xóa được. "
        "Sửa khoản đó để chọn ví khác, hoặc xóa khoản đó trước."
    )
    w_src = make_wallet("Ví nguồn", opened_on=START)
    w_dst = make_wallet("Ví đích", opened_on=START)
    w_other = make_wallet("Ví khác", opened_on=START)
    w_empty = make_wallet("Ví trống", opened_on=START)
    exp = make_category("Chi lặp", flow=CategoryFlow.EXPENSE)

    # Expense repeat blocks trashing its wallet AND deleting its category.
    r_exp = _make_repeat(wallet=w_src, category=exp, first_on=TODAY, now=NOW)
    with pytest.raises(services.WalletHasRepeats):
        vault.trash_entry(w_src.pk, mode=PUBLIC, now=NOW)
    with pytest.raises(services.CategoryInRepeat) as cat_exc:
        services.delete_category(exp.pk)
    assert cat_exc.value.public_message == (
        "Danh mục đang dùng cho một khoản lặp lại: đổi danh mục ở khoản đó trước. "
        "Không thấy khoản đó thì ví của nó đang trong thùng rác: khôi phục ví trước."
    )

    # When a wallet has BOTH an entry and a repeat, WalletHasEntries wins!
    entry = book(w_src, exp, "50000", occurred_on=TODAY)
    with pytest.raises(services.WalletHasEntries):
        vault.trash_entry(w_src.pk, mode=PUBLIC, now=NOW)
    services.delete_ledger_entry(entry.pk, mode=PUBLIC)

    # Moving the repeat away frees the old wallet so it can be trashed.
    services.update_recurring(r_exp.pk, mode=PUBLIC, now=NOW, changes={"wallet": w_other.pk})
    vault.trash_entry(w_src.pk, mode=PUBLIC, now=NOW)
    vault.restore_entry(w_src.pk, mode=PUBLIC, now=NOW)

    # Deleting the repeat frees w_other and the category.
    services.delete_recurring(r_exp.pk, mode=PUBLIC)
    vault.trash_entry(w_other.pk, mode=PUBLIC, now=NOW)
    vault.purge_entry(w_other.pk, mode=PUBLIC)
    with pytest.raises(vault_reads.EntryNotFound):
        selectors.get_wallet(w_other.pk, mode=PUBLIC)

    # Transfer repeat blocks trashing BOTH source and receiving wallet until deleted.
    r_tr = _make_repeat(
        name="Chuyển định kỳ",
        flow=LedgerFlow.TRANSFER,
        wallet=w_src,
        to_wallet=w_dst,
        category=None,
        amount="200000",
        first_on=TODAY,
        now=NOW,
    )
    with pytest.raises(services.WalletHasRepeats):
        vault.trash_entry(w_src.pk, mode=PUBLIC, now=NOW)
    with pytest.raises(services.WalletHasRepeats):
        vault.trash_entry(w_dst.pk, mode=PUBLIC, now=NOW)
    services.delete_recurring(r_tr.pk, mode=PUBLIC)

    # Peer repeat arriving after a wallet was trashed blocks trash (live side), purge,
    # empty_trash (while purging other trashed wallets & entries) and category deletion!
    vault.trash_entry(w_dst.pk, mode=PUBLIC, now=NOW)
    vault.trash_entry(w_empty.pk, mode=PUBLIC, now=NOW)
    received_tr = receive_recurring(
        name="Chuyển từ máy kia",
        flow=LedgerFlow.TRANSFER,
        wallet=w_src,
        to_wallet=w_dst,
        amount=100_000,
        first_on=TODAY,
    )
    received_exp = receive_recurring(
        name="Chi từ máy kia",
        flow=LedgerFlow.EXPENSE,
        wallet=w_dst,
        category=exp,
        amount=100_000,
        first_on=TODAY,
    )
    with pytest.raises(services.WalletHasRepeats):
        vault.trash_entry(w_src.pk, mode=PUBLIC, now=NOW)
    with pytest.raises(services.WalletHasRepeats):
        vault.purge_entry(w_dst.pk, mode=PUBLIC)
    with pytest.raises(services.CategoryInRepeat):
        services.delete_category(exp.pk)

    story = create_fiction(
        mode=PRIVATE,
        now=NOW,
        names=[vault.NewName("Truyện thử xóa lặp", NameLanguage.VI)],
        format=FictionFormat.TEXT,
    )
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.empty_trash(mode=PRIVATE)
    assert Recurring.objects.filter(pk=received_tr.pk).exists()
    assert Recurring.objects.filter(pk=received_exp.pk).exists()
    assert vault_reads.get_trashed_entry(w_dst.pk, mode=PRIVATE).pk == w_dst.pk
    with pytest.raises(vault_reads.EntryNotFound):
        vault_reads.get_trashed_entry(w_empty.pk, mode=PRIVATE)
    with pytest.raises(vault_reads.EntryNotFound):
        vault_reads.get_trashed_entry(story.pk, mode=PRIVATE)


def test_record_turn_wallet_in_other_currency_without_amount_raises_ledger_amount_needed() -> None:
    vnd, usd = currency_id("VND"), currency_id("USD")
    w_vnd = make_wallet("Ngân hàng A", opened_on=START, currency_id=vnd)
    w_vnd2 = make_wallet("Ví VND 2", opened_on=START, currency_id=vnd)
    w_usd = make_wallet("Ví USD", opened_on=START, currency_id=usd)
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    repeat = _make_repeat(
        name="Tiền nhà", wallet=w_vnd, category=exp, amount="4000000", first_on=TODAY, now=NOW
    )

    changes_before = SyncChange.objects.count()
    with pytest.raises(services.LedgerAmountNeeded):
        services.record_turn(repeat.pk, TODAY, mode=PUBLIC, now=NOW, values={"wallet": w_usd.pk})
    assert LedgerEntry.objects.count() == 0
    assert RecurringTurn.objects.count() == 0
    assert SyncChange.objects.count() == changes_before

    # With an explicit USD amount it records cleanly in USD.
    turn_usd = services.record_turn(
        repeat.pk, TODAY, mode=PUBLIC, now=NOW, values={"wallet": w_usd.pk, "amount": "150.50"}
    )
    assert turn_usd.entry is not None
    assert (turn_usd.entry.wallet_id, turn_usd.entry.amount) == (w_usd.pk, 15050)

    # Switching to another wallet of the SAME currency without amount keeps the repeat's amount.
    repeat_same = _make_repeat(
        name="Tiền mạng", wallet=w_vnd, category=exp, amount="250000", first_on=TODAY, now=NOW
    )
    turn_same = services.record_turn(
        repeat_same.pk, TODAY, mode=PUBLIC, now=NOW, values={"wallet": w_vnd2.pk}
    )
    assert turn_same.entry is not None
    assert (turn_same.entry.wallet_id, turn_same.entry.amount) == (w_vnd2.pk, 250_000)

    # Repeat without fixed amount: switching to USD without amount raises InvalidLedgerAmount.
    repeat_none = _make_repeat(
        name="Tiền điện", wallet=w_vnd, category=exp, amount=None, first_on=TODAY, now=NOW
    )
    with pytest.raises(services.InvalidLedgerAmount):
        services.record_turn(
            repeat_none.pk, TODAY, mode=PUBLIC, now=NOW, values={"wallet": w_usd.pk}
        )
    assert not RecurringTurn.objects.filter(recurring=repeat_none).exists()


def test_turn_actions_reject_duplicate_and_cross_state_transitions() -> None:
    w = make_wallet("Ngân hàng A", opened_on=START)
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    r_skip = _make_repeat(
        name="Bỏ qua", wallet=w, category=exp, amount="100000", first_on=TODAY, now=NOW
    )
    r_rec = _make_repeat(
        name="Ghi rồi", wallet=w, category=exp, amount="200000", first_on=TODAY, now=NOW
    )
    r_take = _make_repeat(
        name="Gắn rồi", wallet=w, category=exp, amount="300000", first_on=TODAY, now=NOW
    )
    r_other = _make_repeat(
        name="Lặp khác", wallet=w, category=exp, amount="300000", first_on=TODAY, now=NOW
    )
    e_skip = book(w, exp, "100000", occurred_on=TODAY)
    e_rec = book(w, exp, "200000", occurred_on=TODAY)
    e_take = book(w, exp, "300000", occurred_on=TODAY)

    # Skip once -> skip twice, record after skip, and take after skip are all refused.
    services.skip_turn(r_skip.pk, TODAY, mode=PUBLIC, now=NOW)
    changes = SyncChange.objects.count()
    with pytest.raises(services.TurnChangedMeanwhile):
        services.skip_turn(r_skip.pk, TODAY, mode=PUBLIC, now=NOW)
    with pytest.raises(services.TurnChangedMeanwhile):
        services.record_turn(r_skip.pk, TODAY, mode=PUBLIC, now=NOW)
    with pytest.raises(services.TurnChangedMeanwhile):
        services.take_turn(r_skip.pk, TODAY, entry_id=e_skip.pk, mode=PUBLIC, now=NOW)
    assert SyncChange.objects.count() == changes

    # Record once -> take after record is refused.
    services.record_turn(r_rec.pk, TODAY, mode=PUBLIC, now=NOW)
    changes = SyncChange.objects.count()
    with pytest.raises(services.TurnChangedMeanwhile):
        services.take_turn(r_rec.pk, TODAY, entry_id=e_rec.pk, mode=PUBLIC, now=NOW)
    assert SyncChange.objects.count() == changes

    # Take once -> take twice is refused, and another day taking the same transaction is refused.
    services.take_turn(r_take.pk, TODAY, entry_id=e_take.pk, mode=PUBLIC, now=NOW)
    changes = SyncChange.objects.count()
    with pytest.raises(services.TurnChangedMeanwhile):
        services.take_turn(r_take.pk, TODAY, entry_id=e_take.pk, mode=PUBLIC, now=NOW)
    with pytest.raises(services.SuggestedEntryChanged):
        services.take_turn(r_other.pk, TODAY, entry_id=e_take.pk, mode=PUBLIC, now=NOW)
    assert not RecurringTurn.objects.filter(recurring=r_other).exists()
    assert SyncChange.objects.count() == changes


def test_ledger_entry_names_leaves_out_trashed_wallet_entry() -> None:
    w_live = make_wallet("Ví sống", opened_on=START)
    w_trash = make_wallet("Ví rác", opened_on=START)
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    live_entry = services.create_ledger_entry(
        mode=PUBLIC,
        now=NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_live.pk,
        category_id=exp.pk,
        amount="4000000",
        occurred_on=TODAY,
        note="Tiền nhà",
    )
    trashed_entry = services.create_ledger_entry(
        mode=PUBLIC,
        now=NOW,
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_trash.pk,
        category_id=exp.pk,
        amount="500000",
        occurred_on=TODAY,
        note="Ẩn rác",
    )
    # Put w_trash in the trash directly (as if received or trashed before check).
    Wallet.objects.filter(pk=w_trash.pk).update(deleted_at=NOW)

    for mode in (PrivacyMode.PUBLIC, PrivacyMode.PRIVATE):
        names = sync_checks.ledger_entry_names([live_entry.pk, trashed_entry.pk], mode=mode)
        assert list(names) == [live_entry.pk]
        assert trashed_entry.pk not in names
        assert names[live_entry.pk] == "13/12/2026 · 4 000 000 VND · Ví sống mẫu · Tiền nhà"


def test_take_turn_with_expected_state_refuses_different_matching_transaction() -> None:
    w = make_wallet("Ngân hàng A", opened_on=START)
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    repeat = _make_repeat(
        name="Tiền nhà", wallet=w, category=exp, amount="4000000", first_on=TODAY, now=NOW
    )
    e_exact = book(w, exp, "4000000", occurred_on=TODAY)
    e_other = book(w, exp, "4000000", occurred_on=TODAY - timedelta(days=1))

    [row] = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    assert row.look_alike is not None
    assert row.look_alike.pk == e_exact.pk

    changes_before = SyncChange.objects.count()
    # Both with and without expected_state, a non-suggested matching entry is refused.
    for state_arg in (row.state, None):
        with pytest.raises(services.SuggestedEntryChanged):
            services.take_turn(
                repeat.pk,
                TODAY,
                entry_id=e_other.pk,
                mode=PUBLIC,
                now=NOW,
                expected_state=state_arg,
            )
    assert RecurringTurn.objects.count() == 0
    assert SyncChange.objects.count() == changes_before

    # Passing the suggested transaction itself succeeds.
    taken = services.take_turn(
        repeat.pk,
        TODAY,
        entry_id=e_exact.pk,
        mode=PUBLIC,
        now=NOW,
        expected_state=row.state,
    )
    assert (taken.state, taken.entry_id) == (TurnState.RECORDED, e_exact.pk)


def test_entry_taken_by_trashed_wallet_repeat_stays_taken_and_hides_trashed_repeat() -> None:
    w_a = make_wallet("Ví A", opened_on=START)
    w_b = make_wallet("Ví B", opened_on=START)
    exp = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    r_visible = _make_repeat(
        name="Lặp còn lại", wallet=w_b, category=exp, amount="4000000", first_on=TODAY, now=NOW
    )
    entry = book(w_b, exp, "4000000", occurred_on=TODAY)
    # Simulate a peer repeat & recorded turn arriving on a wallet already trashed locally.
    vault.trash_entry(w_a.pk, mode=PUBLIC, now=NOW)
    r_trashed = receive_recurring(
        name="Lặp ví rác", wallet=w_a, category=exp, amount=4_000_000, first_on=TODAY
    )
    RecurringTurn.objects.create(
        recurring=r_trashed, due_on=TODAY, state=TurnState.RECORDED, entry=entry
    )

    # Only r_visible shows; entry held by the trashed-wallet repeat is NOT offered!
    rows = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    assert [row.recurring.pk for row in rows] == [r_visible.pk]
    assert rows[0].look_alike is None

    # Taking that entry for r_visible is also refused and writes nothing.
    changes_before = SyncChange.objects.count()
    with pytest.raises(services.SuggestedEntryChanged):
        services.take_turn(r_visible.pk, TODAY, entry_id=entry.pk, mode=PUBLIC, now=NOW)
    assert not RecurringTurn.objects.filter(recurring=r_visible).exists()
    assert SyncChange.objects.count() == changes_before

    # Restoring w_a keeps r_trashed settled (it does NOT wake up displaced!).
    vault.restore_entry(w_a.pk, mode=PUBLIC, now=NOW)
    rows_after = recurring.review_rows(mode=PUBLIC, today=TODAY).rows
    assert [row.recurring.pk for row in rows_after] == [r_visible.pk]
