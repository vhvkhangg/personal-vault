"""Wallet checks: agreement rules, ranges, hints, services, and property tests."""

from __future__ import annotations

from datetime import UTC, date, datetime, timedelta
from typing import Any, cast
from uuid import UUID

import pytest
from django.db import IntegrityError, transaction
from django.utils import timezone
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.finance import checks, selectors, services
from apps.finance.checks import (
    HINT_LIMIT,
    CheckInput,
    CheckState,
    HintReason,
    WalletMove,
    compare_wallet_checks,
)
from apps.finance.models import CategoryFlow, LedgerFlow, WalletCheck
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
    uuid7_at,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import made_at
from shared.money import AMOUNT_LIMIT

pytestmark = pytest.mark.django_db
START = date(2026, 1, 1)
DAY = date(2026, 12, 13)  # localdate(NOW) in Vietnam (Asia/Ho_Chi_Minh)


def _make_raw_check(wallet: Any, *, checked_on: date, balance: int, check_id: UUID) -> WalletCheck:
    return WalletCheck.objects.create(
        id=check_id, wallet=wallet, checked_on=checked_on, balance=balance
    )


def _make_raw_entry(
    *,
    entry_id: UUID,
    flow: LedgerFlow,
    wallet: Any,
    amount: int,
    occurred_on: date,
    category: Any = None,
    to_wallet: Any = None,
    to_amount: int | None = None,
) -> Any:
    from apps.finance.models import LedgerEntry

    return LedgerEntry.objects.create(
        id=entry_id,
        flow=flow,
        wallet=wallet,
        amount=amount,
        category=category,
        to_wallet=to_wallet,
        to_amount=to_amount,
        occurred_on=occurred_on,
        note="mẫu",
    )


# --- 1. Pure comparison and agreement rules -----------------------------------------------------


def test_same_day_check_agrees_before_and_after_later_entries_in_order() -> None:
    day = date(2026, 12, 25)
    t_before = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)  # 10:00 VN
    t_check = datetime(2026, 12, 25, 5, 0, tzinfo=UTC)  # 12:00 VN
    t_after1 = datetime(2026, 12, 25, 7, 0, tzinfo=UTC)  # 14:00 VN
    t_after2 = datetime(2026, 12, 25, 9, 0, tzinfo=UTC)  # 16:00 VN
    t_after3 = datetime(2026, 12, 25, 11, 0, tzinfo=UTC)  # 18:00 VN

    m_before = WalletMove(occurred_on=day, id=uuid7_at(t_before, 1), amount=-100)
    m_after1 = WalletMove(occurred_on=day, id=uuid7_at(t_after1, 2), amount=-200)
    m_after2 = WalletMove(occurred_on=day, id=uuid7_at(t_after2, 3), amount=-300)
    m_after3 = WalletMove(occurred_on=day, id=uuid7_at(t_after3, 4), amount=-50)
    moves = [m_after3, m_before, m_after2, m_after1]  # intentionally unsorted

    # Opening 1000:
    # - before check: 900
    # - after 1st later: 700
    # - after 2nd later: 400
    # - after 3rd later (end of day): 350
    c_before = CheckInput(id=uuid7_at(t_check, 1), checked_on=day, balance=900)
    c_after1 = CheckInput(id=uuid7_at(t_check, 2), checked_on=day, balance=700)
    c_after2 = CheckInput(id=uuid7_at(t_check, 3), checked_on=day, balance=400)
    # Second later one alone (900 - 300 = 600) does NOT agree.
    c_second_alone = CheckInput(id=uuid7_at(t_check, 4), checked_on=day, balance=600)
    # Balance from before an entry already entered (1000) does NOT agree.
    c_too_early = CheckInput(id=uuid7_at(t_check, 5), checked_on=day, balance=1000)

    out = compare_wallet_checks(
        opening_balance=1000,
        opened_on=START,
        checks=[c_before, c_after1, c_after2, c_second_alone, c_too_early],
        moves=moves,
    )

    assert out[c_before.id].state is CheckState.MATCHED
    assert (out[c_before.id].ledger_balance, out[c_before.id].difference) == (900, 0)
    assert out[c_before.id].after_match_ids == (m_after3.id, m_after2.id, m_after1.id)
    assert out[c_before.id].entered_after is False

    assert out[c_after1.id].state is CheckState.MATCHED
    assert (out[c_after1.id].ledger_balance, out[c_after1.id].difference) == (700, 0)
    assert out[c_after1.id].after_match_ids == (m_after3.id, m_after2.id)

    assert out[c_after2.id].state is CheckState.MATCHED
    assert (out[c_after2.id].ledger_balance, out[c_after2.id].difference) == (400, 0)
    assert out[c_after2.id].after_match_ids == (m_after3.id,)

    assert out[c_second_alone.id].state is CheckState.OFF
    assert (out[c_second_alone.id].ledger_balance, out[c_second_alone.id].difference) == (350, 250)
    assert out[c_second_alone.id].entered_after is True

    assert out[c_too_early.id].state is CheckState.OFF
    assert (out[c_too_early.id].ledger_balance, out[c_too_early.id].difference) == (350, 650)
    assert out[c_too_early.id].entered_after is True


def test_same_day_check_before_entry_already_entered_with_no_later_entry_is_off() -> None:
    day = date(2026, 12, 25)
    m_before = WalletMove(
        occurred_on=day, id=uuid7_at(datetime(2026, 12, 25, 3, 0, tzinfo=UTC), 1), amount=-100
    )
    chk = CheckInput(
        id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 2), checked_on=day, balance=1000
    )
    out = compare_wallet_checks(
        opening_balance=1000, opened_on=START, checks=[chk], moves=[m_before]
    )
    assert out[chk.id].state is CheckState.OFF
    assert (out[chk.id].ledger_balance, out[chk.id].difference) == (900, 100)
    assert out[chk.id].entered_after is False


def test_same_day_check_picks_last_moment_that_agreed() -> None:
    day = date(2026, 12, 25)
    chk = CheckInput(
        id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 1), checked_on=day, balance=1000
    )
    m1 = WalletMove(
        occurred_on=day, id=uuid7_at(datetime(2026, 12, 25, 6, 0, tzinfo=UTC), 2), amount=+100
    )
    m2 = WalletMove(
        occurred_on=day, id=uuid7_at(datetime(2026, 12, 25, 7, 0, tzinfo=UTC), 3), amount=-100
    )
    m3 = WalletMove(
        occurred_on=day, id=uuid7_at(datetime(2026, 12, 25, 8, 0, tzinfo=UTC), 4), amount=-50
    )
    out = compare_wallet_checks(
        opening_balance=1000, opened_on=START, checks=[chk], moves=[m1, m2, m3]
    )
    assert out[chk.id].state is CheckState.MATCHED
    assert out[chk.id].after_match_ids == (m3.id,)


def test_check_typed_on_later_day_uses_end_of_day_only_even_with_entries_added_after() -> None:
    day = date(2026, 12, 24)
    m_before = WalletMove(
        occurred_on=day, id=uuid7_at(datetime(2026, 12, 24, 5, 0, tzinfo=UTC), 1), amount=-100
    )
    # Check typed on Dec 25 (VN) for Dec 24.
    c_midday = CheckInput(
        id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 2), checked_on=day, balance=900
    )
    c_closing = CheckInput(
        id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 3), checked_on=day, balance=700
    )
    # Entry dated Dec 24 added on Dec 26 (id > check.id).
    m_added_later = WalletMove(
        occurred_on=day, id=uuid7_at(datetime(2026, 12, 26, 5, 0, tzinfo=UTC), 4), amount=-200
    )

    out = compare_wallet_checks(
        opening_balance=1000,
        opened_on=START,
        checks=[c_midday, c_closing],
        moves=[m_before, m_added_later],
    )
    assert out[c_midday.id].state is CheckState.OFF
    assert (out[c_midday.id].ledger_balance, out[c_midday.id].difference) == (700, 200)
    assert out[c_midday.id].entered_after is False

    assert out[c_closing.id].state is CheckState.MATCHED
    assert (out[c_closing.id].ledger_balance, out[c_closing.id].difference) == (700, 0)
    assert out[c_closing.id].after_match_ids == ()


def test_agreement_around_midnight_in_vietnam_time() -> None:
    dec24 = date(2026, 12, 24)
    dec25 = date(2026, 12, 25)
    # 16:59:59 UTC on Dec 24 is 23:59:59 in Vietnam (still Dec 24).
    just_before_midnight = datetime(2026, 12, 24, 16, 59, 59, tzinfo=UTC)
    # 17:00:00 UTC on Dec 24 is 00:00:00 Dec 25 in Vietnam (already Dec 25).
    at_midnight_vn = datetime(2026, 12, 24, 17, 0, 0, tzinfo=UTC)
    later_on_25 = datetime(2026, 12, 24, 18, 0, 0, tzinfo=UTC)  # 01:00 Dec 25 VN

    c_vn_24 = CheckInput(id=uuid7_at(just_before_midnight, 1), checked_on=dec24, balance=1000)
    c_vn_25_for_24 = CheckInput(id=uuid7_at(at_midnight_vn, 2), checked_on=dec24, balance=1000)
    c_vn_25_for_25 = CheckInput(id=uuid7_at(at_midnight_vn, 3), checked_on=dec25, balance=800)

    # Entry dated Dec 24 entered after midnight VN (id > both checks for Dec 24).
    m24_late = WalletMove(occurred_on=dec24, id=uuid7_at(later_on_25, 4), amount=-200)
    # Entry dated Dec 25 entered after c_vn_25_for_25.
    m25_late = WalletMove(occurred_on=dec25, id=uuid7_at(later_on_25, 5), amount=-50)

    out = compare_wallet_checks(
        opening_balance=1000,
        opened_on=START,
        checks=[c_vn_24, c_vn_25_for_24, c_vn_25_for_25],
        moves=[m24_late, m25_late],
    )
    # c_vn_24 was typed on Dec 24 VN -> mid-day check, agrees before m24_late.
    assert out[c_vn_24.id].state is CheckState.MATCHED
    assert out[c_vn_24.id].after_match_ids == (m24_late.id,)
    # c_vn_25_for_24 was typed on Dec 25 VN for Dec 24 -> closing check, m24_late counts -> off.
    assert out[c_vn_25_for_24.id].state is CheckState.OFF
    assert out[c_vn_25_for_24.id].difference == 200
    assert out[c_vn_25_for_24.id].entered_after is False
    # c_vn_25_for_25 was typed on Dec 25 VN for Dec 25 -> m24_late (previous day) counts (=800),
    # m25_late (same day after check) does not spoil it.
    assert out[c_vn_25_for_25.id].state is CheckState.MATCHED
    assert out[c_vn_25_for_25.id].after_match_ids == (m25_late.id,)


def test_entry_of_previous_day_entered_later_always_counts() -> None:
    dec24, dec25 = date(2026, 12, 24), date(2026, 12, 25)
    chk = CheckInput(
        id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 1), checked_on=dec25, balance=1000
    )
    # Dated Dec 24, entered on Dec 25 AFTER the check.
    m_prev_late = WalletMove(
        occurred_on=dec24, id=uuid7_at(datetime(2026, 12, 25, 8, 0, tzinfo=UTC), 2), amount=-100
    )
    out = compare_wallet_checks(
        opening_balance=1000, opened_on=START, checks=[chk], moves=[m_prev_late]
    )
    assert out[chk.id].state is CheckState.OFF
    assert (out[chk.id].ledger_balance, out[chk.id].difference) == (900, 100)
    assert out[chk.id].entered_after is False


def test_transfers_cross_currency_negative_usd_opened_on_before_start_and_trashed_wallet() -> None:
    vnd = make_wallet("Ngân hàng", opened_on=date(2026, 12, 1), opening_balance="1000000")
    usd = make_wallet(
        "Ví USD",
        currency_id=currency_id("USD"),
        opened_on=date(2026, 12, 1),
        opening_balance="100.50",
    )
    card = make_wallet("Thẻ tín dụng", opened_on=date(2026, 12, 1), opening_balance="-2000000")
    trash_wallet = make_wallet("Ví rác", opened_on=date(2026, 12, 1), opening_balance="500000")
    expense = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    # Transfer across currencies: 10.25 USD -> 250000 VND on Dec 5.
    transfer(usd, vnd, "10.25", to_amount="250000", occurred_on=date(2026, 12, 5))
    # Expense on card on Dec 5: -500000 -> -2500000.
    book(card, expense, "500000", occurred_on=date(2026, 12, 5))

    # Trash `trash_wallet` and simulate peer entries touching it.
    vault.trash_entry(trash_wallet.pk, mode=PRIVATE, now=NOW)
    receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=vnd,
        to_wallet=trash_wallet,
        amount=999_999,
        to_amount=999_999,
        occurred_on=date(2026, 12, 5),
    )
    receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=trash_wallet,
        category=expense,
        amount=123_456,
        occurred_on=date(2026, 12, 5),
    )

    # Check on opened_on itself (Dec 1) and after transfer (Dec 5).
    c_vnd_open = services.create_wallet_check(
        vnd.pk, mode=PUBLIC, now=NOW, balance="1000000", checked_on=date(2026, 12, 1)
    )
    c_vnd_5 = services.create_wallet_check(
        vnd.pk, mode=PUBLIC, now=NOW, balance="1250000", checked_on=date(2026, 12, 5)
    )
    c_usd_5 = services.create_wallet_check(
        usd.pk, mode=PUBLIC, now=NOW, balance="90.25", checked_on=date(2026, 12, 5)
    )
    c_card_5 = services.create_wallet_check(
        card.pk, mode=PUBLIC, now=NOW, balance="-2500000", checked_on=date(2026, 12, 5)
    )

    vnd_results = {r.check.pk: r for r in checks.wallet_checks(vnd.pk, mode=PUBLIC)}
    assert vnd_results[c_vnd_open.pk].state is CheckState.MATCHED
    assert vnd_results[c_vnd_open.pk].ledger_balance == 1_000_000
    assert vnd_results[c_vnd_5.pk].state is CheckState.MATCHED
    assert vnd_results[c_vnd_5.pk].ledger_balance == 1_250_000  # trashed transfer ignored

    [usd_res] = checks.wallet_checks(usd.pk, mode=PUBLIC)
    assert usd_res.check.pk == c_usd_5.pk
    assert (usd_res.state, usd_res.ledger_balance, usd_res.difference) == (
        CheckState.MATCHED,
        9025,
        0,
    )

    [card_res] = checks.wallet_checks(card.pk, mode=PUBLIC)
    assert card_res.check.pk == c_card_5.pk
    assert (card_res.state, card_res.ledger_balance, card_res.difference) == (
        CheckState.MATCHED,
        -2_500_000,
        0,
    )

    # Wallet without entries: check on Dec 2, then move opened_on to Dec 10 -> before_start.
    empty = make_wallet("Ví mới", opened_on=date(2026, 12, 1), opening_balance="0")
    old_check = services.create_wallet_check(
        empty.pk, mode=PUBLIC, now=NOW, balance="0", checked_on=date(2026, 12, 2)
    )
    services.update_wallet(
        empty.pk, mode=PUBLIC, now=NOW, changes={"opened_on": date(2026, 12, 10)}
    )

    [before] = checks.wallet_checks(empty.pk, mode=PUBLIC)
    assert before.check.pk == old_check.pk
    assert (before.state, before.ledger_balance, before.difference) == (
        CheckState.BEFORE_START,
        None,
        None,
    )
    detail = checks.check_detail(old_check.pk, mode=PUBLIC)
    assert detail.result == before
    assert (
        detail.since,
        detail.later_match,
        detail.entries,
        detail.entry_count,
        detail.hints,
        detail.more_hints,
        detail.entered_after,
    ) == (None, None, (), 0, (), False, False)
    assert empty.pk not in checks.latest_results([empty.pk, vnd.pk], mode=PUBLIC)
    assert checks.latest_results([empty.pk], mode=PUBLIC) == {}
    assert checks.latest_results([empty.pk, vnd.pk], mode=PUBLIC)[vnd.pk].check.pk == c_vnd_5.pk


def test_latest_results_per_wallet_cross_currency_and_newest_over_older() -> None:
    vnd = make_wallet("Ngân hàng", opened_on=date(2026, 12, 1), opening_balance="1000000")
    usd = make_wallet(
        "Ví USD",
        currency_id=currency_id("USD"),
        opened_on=date(2026, 12, 1),
        opening_balance="100.50",
    )
    card = make_wallet("Thẻ tín dụng", opened_on=date(2026, 12, 1), opening_balance="-2000000")
    before_only = make_wallet("Ví dời", opened_on=date(2026, 12, 1), opening_balance="0")
    no_checks = make_wallet("Ví chưa đối chiếu", opened_on=date(2026, 12, 1), opening_balance="0")

    # Cross-currency transfer on Dec 5: 10.25 USD -> 250000 VND.
    # Balances: vnd = 1,000,000 (Dec 1) -> 1,250,000 (Dec 5); usd = 100.50 -> 90.25.
    transfer(usd, vnd, "10.25", to_amount="250000", occurred_on=date(2026, 12, 5))

    # vnd: older check MATCHED (Dec 1), newer check OFF (Dec 5: typed 1,200,000 vs 1,250,000).
    services.create_wallet_check(
        vnd.pk, mode=PUBLIC, now=NOW, balance="1000000", checked_on=date(2026, 12, 1)
    )
    vnd_newest = services.create_wallet_check(
        vnd.pk, mode=PUBLIC, now=NOW, balance="1200000", checked_on=date(2026, 12, 5)
    )
    # usd: older check OFF (Dec 1: typed 99.00 vs 100.50), newer check MATCHED (Dec 5: 90.25).
    services.create_wallet_check(
        usd.pk, mode=PUBLIC, now=NOW, balance="99.00", checked_on=date(2026, 12, 1)
    )
    usd_newest = services.create_wallet_check(
        usd.pk, mode=PUBLIC, now=NOW, balance="90.25", checked_on=date(2026, 12, 5)
    )
    # card: two checks on the same day Dec 5; first MATCHED (-2,000,000), newer OFF (-1,950,000).
    services.create_wallet_check(
        card.pk, mode=PUBLIC, now=NOW, balance="-2000000", checked_on=date(2026, 12, 5)
    )
    card_newest = services.create_wallet_check(
        card.pk, mode=PUBLIC, now=NOW, balance="-1950000", checked_on=date(2026, 12, 5)
    )
    # before_only: check on Dec 2, then opened_on moved to Dec 10 -> BEFORE_START, omitted.
    services.create_wallet_check(
        before_only.pk, mode=PUBLIC, now=NOW, balance="0", checked_on=date(2026, 12, 2)
    )
    services.update_wallet(
        before_only.pk, mode=PUBLIC, now=NOW, changes={"opened_on": date(2026, 12, 10)}
    )

    latest = checks.latest_results(
        [vnd.pk, usd.pk, card.pk, before_only.pk, no_checks.pk], mode=PUBLIC
    )
    assert set(latest) == {vnd.pk, usd.pk, card.pk}
    assert (
        latest[vnd.pk].check.pk,
        latest[vnd.pk].state,
        latest[vnd.pk].ledger_balance,
        latest[vnd.pk].difference,
    ) == (vnd_newest.pk, CheckState.OFF, 1_250_000, -50_000)
    assert (
        latest[usd.pk].check.pk,
        latest[usd.pk].state,
        latest[usd.pk].ledger_balance,
        latest[usd.pk].difference,
    ) == (usd_newest.pk, CheckState.MATCHED, 9025, 0)
    assert (
        latest[card.pk].check.pk,
        latest[card.pk].state,
        latest[card.pk].ledger_balance,
        latest[card.pk].difference,
    ) == (card_newest.pk, CheckState.OFF, -2_000_000, 50_000)


def _brute_force_compare(
    opening_balance: int,
    opened_on: date,
    check_list: list[CheckInput],
    moves: list[WalletMove],
) -> dict[UUID, tuple[CheckState, int | None, int | None, tuple[UUID, ...], bool]]:
    """Independent reference implementation adding up by hand for every check."""
    out: dict[UUID, tuple[CheckState, int | None, int | None, tuple[UUID, ...], bool]] = {}
    for chk in check_list:
        if chk.checked_on < opened_on:
            out[chk.id] = (CheckState.BEFORE_START, None, None, (), False)
            continue
        prior = sum(m.amount for m in moves if m.occurred_on < chk.checked_on)
        same_day = sorted((m for m in moves if m.occurred_on == chk.checked_on), key=lambda m: m.id)
        end_balance = opening_balance + prior + sum(m.amount for m in same_day)
        created = made_at(chk.id)
        same_day_typed = created is not None and timezone.localdate(created) == chk.checked_on
        if not same_day_typed:
            if chk.balance == end_balance:
                out[chk.id] = (CheckState.MATCHED, end_balance, 0, (), False)
            else:
                out[chk.id] = (CheckState.OFF, end_balance, chk.balance - end_balance, (), False)
            continue
        before = [m for m in same_day if m.id < chk.id]
        after = [m for m in same_day if m.id > chk.id]
        running = opening_balance + prior + sum(m.amount for m in before)
        matched_pos: int | None = 0 if running == chk.balance else None
        for idx, move in enumerate(after, start=1):
            running += move.amount
            if running == chk.balance:
                matched_pos = idx
        if matched_pos is not None:
            remaining = tuple(m.id for m in reversed(after[matched_pos:]))
            out[chk.id] = (CheckState.MATCHED, chk.balance, 0, remaining, False)
        else:
            out[chk.id] = (
                CheckState.OFF,
                end_balance,
                chk.balance - end_balance,
                (),
                bool(after),
            )
    return out


_BASE_DAY = date(2026, 12, 1)


@settings(max_examples=80, deadline=None)
@given(
    opening=st.integers(min_value=-1000, max_value=1000),
    opened_offset=st.integers(min_value=0, max_value=5),
    raw_moves=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=10),  # occurred_on offset
            st.integers(min_value=0, max_value=12),  # created day offset
            st.integers(min_value=0, max_value=23),  # UTC hour
            st.integers(min_value=-500, max_value=500).filter(lambda x: x != 0),
        ),
        max_size=20,
    ),
    raw_checks=st.lists(
        st.tuples(
            st.integers(min_value=0, max_value=10),  # checked_on offset
            st.integers(min_value=0, max_value=12),  # created day offset
            st.integers(min_value=0, max_value=23),  # UTC hour
            st.integers(min_value=-2000, max_value=2000),
        ),
        max_size=12,
    ),
)
def test_compare_wallet_checks_matches_adding_up_by_hand(
    opening: int,
    opened_offset: int,
    raw_moves: list[tuple[int, int, int, int]],
    raw_checks: list[tuple[int, int, int, int]],
) -> None:
    opened_on = _BASE_DAY + timedelta(days=opened_offset)
    moves = [
        WalletMove(
            occurred_on=_BASE_DAY + timedelta(days=occ),
            id=uuid7_at(
                datetime(2026, 12, 1, hour, 0, tzinfo=UTC) + timedelta(days=cday),
                seq=i + 1,
            ),
            amount=amt,
        )
        for i, (occ, cday, hour, amt) in enumerate(raw_moves)
    ]
    check_inputs = [
        CheckInput(
            id=uuid7_at(
                datetime(2026, 12, 1, hour, 0, tzinfo=UTC) + timedelta(days=cday),
                seq=1000 + i,
            ),
            checked_on=_BASE_DAY + timedelta(days=c_occ),
            balance=bal,
        )
        for i, (c_occ, cday, hour, bal) in enumerate(raw_checks)
    ]

    expected = _brute_force_compare(opening, opened_on, check_inputs, moves)
    actual = compare_wallet_checks(
        opening_balance=opening, opened_on=opened_on, checks=check_inputs, moves=moves
    )
    assert set(actual) == set(expected)
    for cid, exp in expected.items():
        got = actual[cid]
        assert (
            got.state,
            got.ledger_balance,
            got.difference,
            got.after_match_ids,
            got.entered_after,
        ) == exp


# --- 2. Computed on every view, nothing written by reading --------------------------------------


def test_old_result_changes_with_ledger_and_opening_balance_edits_and_reading_writes_nothing(
    django_assert_num_queries: Any,
) -> None:
    wallet = make_wallet("Ngân hàng", opened_on=START, opening_balance="1000000")
    expense = make_category("Chi tiêu", flow=CategoryFlow.EXPENSE)
    e1 = book(wallet, expense, "100000", occurred_on=date(2026, 12, 1))
    chk = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="900000", checked_on=date(2026, 12, 5)
    )
    outbox_before = SyncChange.objects.count()

    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].state is CheckState.MATCHED

    # Edit an old entry -> off; undo -> matched.
    services.update_ledger_entry(e1.pk, mode=PUBLIC, now=NOW, changes={"amount": "150000"})
    res = checks.wallet_checks(wallet.pk, mode=PUBLIC)[0]
    assert (res.state, res.difference) == (CheckState.OFF, 50_000)
    services.update_ledger_entry(e1.pk, mode=PUBLIC, now=NOW, changes={"amount": "100000"})
    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].state is CheckState.MATCHED

    # New entry of an older date -> off; delete it -> matched.
    extra = book(wallet, expense, "20000", occurred_on=date(2026, 12, 3))
    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].difference == 20_000
    services.delete_ledger_entry(extra.pk, mode=PUBLIC)
    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].state is CheckState.MATCHED

    # Delete original entry -> off; re-enter -> matched.
    services.delete_ledger_entry(e1.pk, mode=PUBLIC)
    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].difference == -100_000
    book(wallet, expense, "100000", occurred_on=date(2026, 12, 1))
    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].state is CheckState.MATCHED

    # New opening balance -> off; undo -> matched.
    services.update_wallet(wallet.pk, mode=PUBLIC, now=NOW, changes={"opening_balance": "1050000"})
    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].difference == -50_000
    services.update_wallet(wallet.pk, mode=PUBLIC, now=NOW, changes={"opening_balance": "1000000"})
    assert checks.wallet_checks(wallet.pk, mode=PUBLIC)[0].state is CheckState.MATCHED

    # Reading writes nothing (no outbox rows, no rev change).
    outbox_mid = SyncChange.objects.count()
    assert outbox_mid > outbox_before
    rev_before = WalletCheck.objects.get(pk=chk.pk).rev
    checks.wallet_checks(wallet.pk, mode=PUBLIC)
    checks.latest_results([wallet.pk], mode=PUBLIC)
    checks.check_detail(chk.pk, mode=PUBLIC)
    assert SyncChange.objects.count() == outbox_mid
    assert WalletCheck.objects.get(pk=chk.pk).rev == rev_before

    # latest_results makes no ledger query when there are no checks, and bounded queries with many.
    no_checks_wallet = make_wallet("Ví trống", opened_on=START, opening_balance="0")
    with django_assert_num_queries(1):
        assert checks.latest_results([no_checks_wallet.pk], mode=PUBLIC) == {}
    with django_assert_num_queries(0):
        assert checks.latest_results([], mode=PUBLIC) == {}

    extra_wallets = [
        make_wallet(f"Ví đếm {i}", opened_on=START, opening_balance="100000") for i in range(4)
    ]
    for w in extra_wallets:
        for d in range(1, 5):
            book(w, expense, "1000", occurred_on=date(2026, 12, d))
            services.create_wallet_check(
                w.pk, mode=PUBLIC, now=NOW, balance="90000", checked_on=date(2026, 12, d)
            )
    with django_assert_num_queries(2):
        latest = checks.latest_results([w.pk for w in extra_wallets], mode=PUBLIC)
    assert set(latest) == {w.pk for w in extra_wallets}
    with django_assert_num_queries(3):
        assert len(checks.wallet_checks(extra_wallets[0].pk, mode=PUBLIC)) == 4
    sample_check = latest[extra_wallets[0].pk].check
    with django_assert_num_queries(5):
        assert checks.check_detail(sample_check.pk, mode=PUBLIC).result.state is CheckState.OFF


# --- 3. `since`, `entries`, `later_match`, and same-day walk-through ----------------------------


def test_since_entries_range_later_match_and_entry_before_opened_on() -> None:
    wallet = make_wallet("Ngân hàng", opened_on=date(2026, 12, 1), opening_balance="1000000")
    expense = make_category("Chi", flow=CategoryFlow.EXPENSE)

    # An entry dated before opened_on (as if from the other machine).
    pre_open = receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=wallet,
        category=expense,
        amount=50_000,
        occurred_on=date(2026, 11, 20),
    )
    e_day3 = book(wallet, expense, "5000", occurred_on=date(2026, 12, 3))
    e_before_since = book(wallet, expense, "10000", occurred_on=date(2026, 12, 4))
    e_on_since = book(wallet, expense, "20000", occurred_on=date(2026, 12, 5))
    e_middle = book(wallet, expense, "30000", occurred_on=date(2026, 12, 7))
    e_on_check = book(wallet, expense, "40000", occurred_on=date(2026, 12, 10))
    e_after_check = book(wallet, expense, "60000", occurred_on=date(2026, 12, 11))

    # Balances by date:
    # Nov 20: 950k, Dec 3: 945k, Dec 4: 935k, Dec 5: 915k, Dec 7: 885k, Dec 10: 845k, Dec 11: 785k.
    # Two earlier checks that agree (Dec 4 and Dec 5): `since` for Dec 10 must be the nearer one.
    services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="935000", checked_on=date(2026, 12, 4)
    )
    c5_match = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="915000", checked_on=date(2026, 12, 5)
    )
    c5_off = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="910000", checked_on=date(2026, 12, 5)
    )
    # Check on Dec 7 that is off (should NOT become `since` for Dec 10).
    services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="800000", checked_on=date(2026, 12, 7)
    )
    # Target check on Dec 10, off (typed 855k vs app 845k).
    c10_off = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="855000", checked_on=date(2026, 12, 10)
    )
    # Later check on Dec 11 that agrees (785k) -> becomes later_match for earlier off checks.
    c11_match = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="785000", checked_on=date(2026, 12, 11)
    )

    # For c10_off: `since` is c5_match (nearer than Dec 4 match; not c5_off, Dec 7 off, or Dec 11).
    detail10 = checks.check_detail(c10_off.pk, mode=PUBLIC)
    assert detail10.since is not None
    assert detail10.since.pk == c5_match.pk
    assert detail10.later_match is not None
    assert detail10.later_match.pk == c11_match.pk
    assert [e.pk for e in detail10.entries] == [e_on_check.pk, e_middle.pk, e_on_since.pk]
    assert detail10.entry_count == 3
    assert e_before_since.pk not in {e.pk for e in detail10.entries}
    assert e_after_check.pk not in {e.pk for e in detail10.entries}
    # Loaded through with_ledger_wallet_names.
    assert detail10.entries[0].wallet_name == "Ngân hàng mẫu"

    # Two checks on the same day: id decides. c5_off sees c5_match as `since` (not Dec 4 match).
    detail5_off = checks.check_detail(c5_off.pk, mode=PUBLIC)
    assert detail5_off.since is not None
    assert detail5_off.since.pk == c5_match.pk
    assert detail5_off.later_match is not None
    assert detail5_off.later_match.pk == c11_match.pk
    assert [e.pk for e in detail5_off.entries] == [e_on_since.pk]

    # When there is NO `since`, every entry up to checked_on is listed, including pre-opened_on.
    c3_off = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="900000", checked_on=date(2026, 12, 3)
    )
    detail3 = checks.check_detail(c3_off.pk, mode=PUBLIC)
    assert detail3.since is None
    assert detail3.later_match is not None
    assert detail3.later_match.pk == c11_match.pk
    assert [e.pk for e in detail3.entries] == [e_day3.pk, pre_open.pk]
    assert detail3.entry_count == 2

    # Matched check: `later_match` is None, `since` is newest earlier matching check.
    detail11 = checks.check_detail(c11_match.pk, mode=PUBLIC)
    assert detail11.result.state is CheckState.MATCHED
    assert detail11.since is not None
    assert detail11.since.pk == c5_match.pk
    assert detail11.later_match is None
    assert detail11.entries == ()
    assert detail11.hints == ()


def test_same_day_missing_chi_entered_on_both_machines_agrees_and_lists_second() -> None:
    wallet = make_wallet("Tiền mặt", opened_on=START, opening_balance="1000000")
    expense = make_category("Ăn trưa", flow=CategoryFlow.EXPENSE)
    day = date(2026, 12, 25)

    # Check typed on Dec 25 VN: 950,000 (missing one 50,000 Chi).
    chk = _make_raw_check(
        wallet,
        checked_on=day,
        balance=950_000,
        check_id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 1),
    )
    # Machine 1 enters Chi 50,000; Machine 2 also enters Chi 50,000 after it.
    first = _make_raw_entry(
        entry_id=uuid7_at(datetime(2026, 12, 25, 5, 5, tzinfo=UTC), 2),
        flow=LedgerFlow.EXPENSE,
        wallet=wallet,
        category=expense,
        amount=50_000,
        occurred_on=day,
    )
    second = _make_raw_entry(
        entry_id=uuid7_at(datetime(2026, 12, 25, 5, 10, tzinfo=UTC), 3),
        flow=LedgerFlow.EXPENSE,
        wallet=wallet,
        category=expense,
        amount=50_000,
        occurred_on=day,
    )

    detail = checks.check_detail(chk.pk, mode=PUBLIC)
    assert detail.result.state is CheckState.MATCHED
    assert (detail.result.ledger_balance, detail.result.difference) == (950_000, 0)
    assert [e.pk for e in detail.entries] == [second.pk]
    assert detail.entry_count == 1
    assert detail.hints == ()
    assert first.pk not in {e.pk for e in detail.entries}


# --- 4. Hints: all three kinds, signs, transfers, edge cases, limits ----------------------------


def test_hints_positive_difference_covers_extra_wrong_way_other_wallet_and_near_misses() -> None:
    # Target wallet: opening 1,000,000.
    wallet = make_wallet("Ngân hàng A", opened_on=START, opening_balance="1000000")
    other_vnd = make_wallet("Tiền mặt", opened_on=START, opening_balance="1000000")
    other_vnd2 = make_wallet("Ví phụ", opened_on=START, opening_balance="1000000")
    other_usd = make_wallet(
        "Ví USD", currency_id=currency_id("USD"), opened_on=START, opening_balance="1000.00"
    )
    expense = make_category("Chi", flow=CategoryFlow.EXPENSE)
    income = make_category("Thu", flow=CategoryFlow.INCOME)

    # Matching check on Dec 5 establishes `since` = Dec 5.
    services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="1000000", checked_on=date(2026, 12, 5)
    )

    # Entries inside range [Dec 5, Dec 10] with target difference d = +200,000:
    # 1. `extra` (Chi 200k -> s = -200k, -s = +200k)
    extra_chi = book(wallet, expense, "200000", occurred_on=date(2026, 12, 6))
    # 2. `extra` via transfer OUT (200k -> s = -200k)
    extra_xfer_out = transfer(wallet, other_vnd, "200000", occurred_on=date(2026, 12, 7))
    # 3. `wrong_way` (Chi 100k -> s = -100k, -2s = +200k)
    wrong_chi = book(wallet, expense, "100000", occurred_on=date(2026, 12, 8))
    # 4. `wrong_way` via transfer OUT (100k -> s = -100k, -2s = +200k)
    wrong_xfer_out = transfer(wallet, other_vnd, "100000", occurred_on=date(2026, 12, 9))
    # 5. `other_wallet` (Thu 200k on other_vnd -> s = +200k == d)
    other_inc = book(other_vnd, income, "200000", occurred_on=date(2026, 12, 8))
    # 6. `other_wallet` via transfer IN on another VND wallet (cross-currency 8 USD -> 200k VND)
    other_xfer_in = transfer(
        other_usd, other_vnd2, "8.00", to_amount="200000", occurred_on=date(2026, 12, 9)
    )

    # Near misses that MUST NOT appear:
    # - One unit more / less
    book(wallet, expense, "199999", occurred_on=date(2026, 12, 6))
    book(wallet, expense, "200001", occurred_on=date(2026, 12, 6))
    book(other_vnd, income, "199999", occurred_on=date(2026, 12, 6))
    book(other_vnd, income, "200001", occurred_on=date(2026, 12, 6))
    # - Wrong sign on other wallet (Chi 200k on other_vnd has s = -200k != +200k)
    book(other_vnd, expense, "200000", occurred_on=date(2026, 12, 7))
    # - Another currency (2000.00 USD = 200000 minor units, different currency)
    book(other_usd, income, "2000.00", occurred_on=date(2026, 12, 7))
    # - One day outside range (Dec 4 and Dec 11)
    book(wallet, expense, "200000", occurred_on=date(2026, 12, 4))
    book(other_vnd, income, "200000", occurred_on=date(2026, 12, 4))
    book(wallet, expense, "200000", occurred_on=date(2026, 12, 11))
    book(other_vnd, income, "200000", occurred_on=date(2026, 12, 11))
    # - Entry naming THIS wallet (transfer from other_vnd -> wallet of 200k has s = +200k on wallet,
    #   and transfer from wallet -> other_vnd2 of 200k has s = +200k on other_vnd2):
    #   already tested extra_xfer_out (wallet->other_vnd); also transfer other_vnd->wallet 200k
    #   touches `wallet` so must NEVER be `other_wallet`!
    touches_self_in = transfer(other_vnd, wallet, "200000", occurred_on=date(2026, 12, 6))

    # Re-anchor Dec 5 check after Dec 4 entry (balance on Dec 5 is 800,000).
    services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="800000", checked_on=date(2026, 12, 5)
    )
    # Current end-of-day balance on Dec 10 for `wallet`:
    # 1,000,000 - 200k (Dec4) - 200k - 200k - 100k - 100k - 199,999 - 200,001 + 200k = 0.
    # Set check balance = +200,000 -> d = +200,000.
    chk = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="200000", checked_on=date(2026, 12, 10)
    )
    detail = checks.check_detail(chk.pk, mode=PUBLIC)
    assert detail.result.difference == 200_000
    found = {(h.entry.pk, h.reason) for h in detail.hints}
    assert found == {
        (extra_chi.pk, HintReason.EXTRA),
        (extra_xfer_out.pk, HintReason.EXTRA),
        (wrong_chi.pk, HintReason.WRONG_WAY),
        (wrong_xfer_out.pk, HintReason.WRONG_WAY),
        (other_inc.pk, HintReason.OTHER_WALLET),
        (other_xfer_in.pk, HintReason.OTHER_WALLET),
    }
    assert touches_self_in.pk not in {h.entry.pk for h in detail.hints}
    # Ordered newest first across all three kinds together.
    keys = [(h.entry.occurred_on, h.entry.pk) for h in detail.hints]
    assert keys == sorted(keys, reverse=True)


def test_hints_negative_difference_and_odd_amount_half() -> None:
    wallet = make_wallet("Ngân hàng A", opened_on=START, opening_balance="1000000")
    other_vnd = make_wallet("Tiền mặt", opened_on=START, opening_balance="1000000")
    other_usd = make_wallet(
        "Ví USD", currency_id=currency_id("USD"), opened_on=START, opening_balance="100.00"
    )
    expense = make_category("Chi", flow=CategoryFlow.EXPENSE)
    income = make_category("Thu", flow=CategoryFlow.INCOME)

    # Target d = -200,000:
    extra_thu = book(wallet, income, "200000", occurred_on=date(2026, 12, 6))
    extra_xfer_in = transfer(other_vnd, wallet, "200000", occurred_on=date(2026, 12, 7))
    wrong_thu = book(wallet, income, "100000", occurred_on=date(2026, 12, 8))
    wrong_xfer_in = transfer(other_vnd, wallet, "100000", occurred_on=date(2026, 12, 9))
    other_chi = book(other_vnd, expense, "200000", occurred_on=date(2026, 12, 8))
    # Cross-currency transfer OUT from another VND wallet -> USD wallet: sending leg is -200k VND.
    other_xfer_out = transfer(
        other_vnd, other_usd, "200000", to_amount="8.00", occurred_on=date(2026, 12, 9)
    )
    # Transfer involving `wallet` as to_wallet (extra_xfer_in) MUST NOT be `other_wallet`
    # even though its sending leg on other_vnd is -200k!

    # Balance on Dec 10: 1,000,000 + 200k + 200k + 100k + 100k = 1,600,000.
    # Check 1,400,000 -> d = -200,000.
    chk = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="1400000", checked_on=date(2026, 12, 10)
    )
    detail = checks.check_detail(chk.pk, mode=PUBLIC)
    assert detail.result.difference == -200_000
    assert {(h.entry.pk, h.reason) for h in detail.hints} == {
        (extra_thu.pk, HintReason.EXTRA),
        (extra_xfer_in.pk, HintReason.EXTRA),
        (wrong_thu.pk, HintReason.WRONG_WAY),
        (wrong_xfer_in.pk, HintReason.WRONG_WAY),
        (other_chi.pk, HintReason.OTHER_WALLET),
        (other_xfer_out.pk, HintReason.OTHER_WALLET),
    }

    # Odd difference d = -101: neither 50 nor 51 matches wrong_way!
    odd_wallet = make_wallet("Ví lẻ", opened_on=START, opening_balance="1000")
    book(odd_wallet, income, "50", occurred_on=date(2026, 12, 6))
    book(odd_wallet, income, "51", occurred_on=date(2026, 12, 6))
    # Balance is 1101; check 1000 -> d = -101.
    odd_chk = services.create_wallet_check(
        odd_wallet.pk, mode=PUBLIC, now=NOW, balance="1000", checked_on=date(2026, 12, 6)
    )
    assert checks.check_detail(odd_chk.pk, mode=PUBLIC).hints == ()


def test_hints_cap_at_20_and_find_hint_older_than_200_newest_entries() -> None:
    wallet = make_wallet("Ví lớn", opened_on=START, opening_balance="10000000")
    other = make_wallet("Ví khác", opened_on=START, opening_balance="10000000")
    expense = make_category("Chi", flow=CategoryFlow.EXPENSE)

    # 1. Old hint older than the 200 newest entries.
    old_hint = book(wallet, expense, "77777", occurred_on=date(2026, 1, 2))
    # Add 205 newer entries of 1000 each (so old_hint is outside the 200 newest).
    newer = [
        book(wallet, expense, "1000", occurred_on=date(2026, 2, 1) + timedelta(days=i % 28))
        for i in range(205)
    ]

    # Balance = 10,000,000 - 77,777 - 205,000 = 9,717,223.
    # Check = 9,795,000 -> d = +77,777 -> matches old_hint as EXTRA!
    chk = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="9795000", checked_on=date(2026, 12, 10)
    )
    detail = checks.check_detail(chk.pk, mode=PUBLIC)
    assert detail.entry_count == 206
    expected_200 = [
        e.pk for e in sorted([old_hint, *newer], key=lambda e: (e.occurred_on, e.pk), reverse=True)
    ][:200]
    assert [e.pk for e in detail.entries] == expected_200
    assert old_hint.pk not in expected_200
    assert [(h.entry.pk, h.reason) for h in detail.hints] == [(old_hint.pk, HintReason.EXTRA)]
    assert detail.more_hints is False

    # 2. 21 hints across kinds -> 20 newest and more_hints=True; 20 -> more_hints=False.
    w2 = make_wallet("Ví nhiều gợi ý", opened_on=START, opening_balance="1000000")
    income = make_category("Thu", flow=CategoryFlow.INCOME)
    own_hints = [book(w2, expense, "5000", occurred_on=date(2026, 12, 1)) for _ in range(10)]
    other_hints = [book(other, income, "5000", occurred_on=date(2026, 12, 2)) for _ in range(11)]
    all_21 = own_hints + other_hints
    chk21 = services.create_wallet_check(
        w2.pk, mode=PUBLIC, now=NOW, balance="955000", checked_on=date(2026, 12, 10)
    )
    d21 = checks.check_detail(chk21.pk, mode=PUBLIC)
    assert len(d21.hints) == HINT_LIMIT
    assert d21.more_hints is True
    expected_top_20 = sorted(all_21, key=lambda e: (e.occurred_on, e.pk), reverse=True)[:HINT_LIMIT]
    assert [h.entry.pk for h in d21.hints] == [e.pk for e in expected_top_20]

    # Delete 1 hint -> exactly 20 -> more_hints=False.
    services.delete_ledger_entry(other_hints[0].pk, mode=PUBLIC)
    d20 = checks.check_detail(chk21.pk, mode=PUBLIC)
    assert len(d20.hints) == HINT_LIMIT
    assert d20.more_hints is False


def test_other_wallet_hints_without_since_stop_at_wallet_opened_on() -> None:
    wallet = make_wallet("Ví mới", opened_on=date(2026, 12, 5), opening_balance="1000000")
    other = make_wallet("Ví cũ", opened_on=START, opening_balance="1000000")
    expense = make_category("Chi", flow=CategoryFlow.EXPENSE)

    # Other wallet: one day before `wallet.opened_on` (cannot move here) vs on `opened_on`.
    book(other, expense, "50000", occurred_on=date(2026, 12, 4))
    on_start = book(other, expense, "50000", occurred_on=date(2026, 12, 5))
    # Own pre-opened_on entry (from peer) stays in `entries` and own hints without lower bound.
    own_before_start = receive_ledger_entry(
        flow=LedgerFlow.INCOME,
        wallet=wallet,
        category=make_category("Thu", flow=CategoryFlow.INCOME),
        amount=50_000,
        occurred_on=date(2026, 12, 4),
    )

    # Wallet balance on Dec 10: 1,000,000 + 50,000 = 1,050,000. Check 1,000,000 -> d = -50,000.
    chk = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="1000000", checked_on=date(2026, 12, 10)
    )
    detail = checks.check_detail(chk.pk, mode=PUBLIC)
    assert detail.since is None
    assert [e.pk for e in detail.entries] == [own_before_start.pk]
    assert {(h.entry.pk, h.reason) for h in detail.hints} == {
        (on_start.pk, HintReason.OTHER_WALLET),
        (own_before_start.pk, HintReason.EXTRA),
    }


# --- 5. Services, refusals, closed/trashed/purged wallets ---------------------------------------


def test_create_wallet_check_defaults_to_today_in_vietnam_time_and_records_every_call() -> None:
    wallet = make_wallet("Tiền mặt", opened_on=START, opening_balance="100000")
    expense = make_category("Chi", flow=CategoryFlow.EXPENSE)

    # NOW is 2026-12-12 18:00 UTC -> already 2026-12-13 in Vietnam.
    default_day = services.create_wallet_check(wallet.pk, mode=PUBLIC, now=NOW, balance="100000")
    assert default_day.checked_on == DAY
    assert default_day.balance == 100_000
    assert str(default_day) == str(default_day.pk)
    assert SyncChange.objects.filter(entity="finance.walletcheck").count() == 1

    # Typing the same figure twice through the service still inserts two checks and outbox rows.
    second_call = services.create_wallet_check(
        wallet.pk, mode=PUBLIC, now=NOW, balance="100000", checked_on=DAY
    )
    assert second_call.pk != default_day.pk
    assert WalletCheck.objects.filter(wallet=wallet).count() == 2
    assert (
        SyncChange.objects.filter(
            entity="finance.walletcheck", entity_id__in=[default_day.pk, second_call.pk]
        ).count()
        == 2
    )

    # Same day (fixed Vietnam-time moments): noon check agrees (100k), evening Chi 20k entered,
    # second check of 100k is off by 20k while the noon check stays matched.
    same_day_wallet = make_wallet("Ví trong ngày", opened_on=START, opening_balance="100000")
    noon = _make_raw_check(
        same_day_wallet,
        checked_on=DAY,
        balance=100_000,
        check_id=uuid7_at(datetime(2026, 12, 13, 5, 0, tzinfo=UTC), 1),
    )
    _make_raw_entry(
        entry_id=uuid7_at(datetime(2026, 12, 13, 11, 0, tzinfo=UTC), 2),
        flow=LedgerFlow.EXPENSE,
        wallet=same_day_wallet,
        category=expense,
        amount=20_000,
        occurred_on=DAY,
    )
    evening = _make_raw_check(
        same_day_wallet,
        checked_on=DAY,
        balance=100_000,
        check_id=uuid7_at(datetime(2026, 12, 13, 12, 0, tzinfo=UTC), 3),
    )
    same_day_results = {
        r.check.pk: r for r in checks.wallet_checks(same_day_wallet.pk, mode=PUBLIC)
    }
    assert (same_day_results[noon.pk].state, same_day_results[noon.pk].difference) == (
        CheckState.MATCHED,
        0,
    )
    assert (
        same_day_results[evening.pk].state,
        same_day_results[evening.pk].ledger_balance,
        same_day_results[evening.pk].difference,
    ) == (CheckState.OFF, 80_000, 20_000)

    # Next day for that date: noon check made on `yesterday` agrees (100k), evening Chi 20k entered,
    # owner types 100k again later for `yesterday` -> second check is off by 20k while the first
    # stays matched.
    yesterday = date(2026, 6, 12)
    next_day_wallet = make_wallet("Ví hôm sau", opened_on=START, opening_balance="100000")
    first_yday = _make_raw_check(
        next_day_wallet,
        checked_on=yesterday,
        balance=100_000,
        check_id=uuid7_at(datetime(2026, 6, 12, 5, 0, tzinfo=UTC), 1),
    )
    _make_raw_entry(
        entry_id=uuid7_at(datetime(2026, 6, 12, 11, 0, tzinfo=UTC), 2),
        flow=LedgerFlow.EXPENSE,
        wallet=next_day_wallet,
        category=expense,
        amount=20_000,
        occurred_on=yesterday,
    )
    second_yday = services.create_wallet_check(
        next_day_wallet.pk, mode=PUBLIC, now=NOW, balance="100000", checked_on=yesterday
    )
    assert second_yday.pk != first_yday.pk
    assert WalletCheck.objects.filter(wallet=next_day_wallet).count() == 2
    assert SyncChange.objects.filter(
        entity="finance.walletcheck", entity_id=second_yday.pk
    ).exists()
    next_day_results = {
        r.check.pk: r for r in checks.wallet_checks(next_day_wallet.pk, mode=PUBLIC)
    }
    assert (next_day_results[first_yday.pk].state, next_day_results[first_yday.pk].difference) == (
        CheckState.MATCHED,
        0,
    )
    assert (
        next_day_results[second_yday.pk].state,
        next_day_results[second_yday.pk].ledger_balance,
        next_day_results[second_yday.pk].difference,
    ) == (CheckState.OFF, 80_000, 20_000)


def test_create_wallet_check_refusals_and_model_constraints() -> None:
    wallet = make_wallet("Ngân hàng", opened_on=date(2026, 6, 1), opening_balance="0")

    # After today (NOW localdate is 2026-12-13).
    with pytest.raises(services.InvalidCheckDate):
        services.create_wallet_check(
            wallet.pk, mode=PUBLIC, now=NOW, balance="0", checked_on=date(2026, 12, 14)
        )
    # Non-date / datetime.
    with pytest.raises(services.InvalidCheckDate):
        services.create_wallet_check(wallet.pk, mode=PUBLIC, now=NOW, balance="0", checked_on=NOW)
    with pytest.raises(services.InvalidCheckDate):
        services.create_wallet_check(
            wallet.pk, mode=PUBLIC, now=NOW, balance="0", checked_on=cast(Any, "2026-12-13")
        )
    # Before wallet start.
    with pytest.raises(services.CheckBeforeWalletStart):
        services.create_wallet_check(
            wallet.pk, mode=PUBLIC, now=NOW, balance="0", checked_on=date(2026, 5, 31)
        )
    # Bad balance.
    with pytest.raises(services.InvalidWalletAmount):
        services.create_wallet_check(wallet.pk, mode=PUBLIC, now=NOW, balance="1,000")
    with pytest.raises(services.InvalidWalletAmount):
        services.create_wallet_check(wallet.pk, mode=PUBLIC, now=NOW, balance="12.5")
    # Too large.
    with pytest.raises(services.FinanceAmountOutOfRange):
        services.create_wallet_check(wallet.pk, mode=PUBLIC, now=NOW, balance=str(AMOUNT_LIMIT))
    with pytest.raises(services.FinanceAmountOutOfRange):
        services.create_wallet_check(wallet.pk, mode=PUBLIC, now=NOW, balance=f"-{AMOUNT_LIMIT}")

    # Database constraints guard direct writes too.
    for kwargs in (
        {"checked_on": DAY, "balance": AMOUNT_LIMIT},
        {"checked_on": DAY, "balance": -AMOUNT_LIMIT},
        {"checked_on": date(1899, 12, 31), "balance": 0},
        {"checked_on": date(2101, 1, 1), "balance": 0},
    ):
        with pytest.raises(IntegrityError), transaction.atomic():
            WalletCheck.objects.create(wallet=wallet, **kwargs)


def test_closed_trashed_unknown_wallets_delete_and_wallet_purge() -> None:
    closed = make_wallet("Ví đóng", opened_on=START, opening_balance="500000")
    services.update_wallet(closed.pk, mode=PUBLIC, now=NOW, changes={"closed": True})
    other = make_wallet("Ví khác", opened_on=START, opening_balance="0")

    # Closed wallet can be checked and its checks deleted.
    chk = services.create_wallet_check(closed.pk, mode=PUBLIC, now=NOW, balance="500000")
    assert checks.wallet_checks(closed.pk, mode=PUBLIC)[0].state is CheckState.MATCHED
    # Deleting under the wrong wallet id is 404 and leaves it intact.
    with pytest.raises(selectors.WalletCheckNotFound):
        services.delete_wallet_check(chk.pk, mode=PUBLIC, wallet_id=other.pk)
    assert WalletCheck.objects.filter(pk=chk.pk).exists()
    services.delete_wallet_check(chk.pk, mode=PUBLIC)
    assert not WalletCheck.objects.filter(pk=chk.pk).exists()

    # Unknown wallet.
    unknown = uuid7_at(NOW, 99)
    with pytest.raises(vault_reads.EntryNotFound):
        services.create_wallet_check(unknown, mode=PUBLIC, now=NOW, balance="0")
    with pytest.raises(vault_reads.EntryNotFound):
        checks.wallet_checks(unknown, mode=PUBLIC)
    with pytest.raises(selectors.WalletCheckNotFound):
        selectors.get_wallet_check(unknown, mode=PUBLIC)

    # Wallet with a check (and no entries) CAN be trashed and purged.
    c_on_other = services.create_wallet_check(other.pk, mode=PUBLIC, now=NOW, balance="0")
    vault.trash_entry(other.pk, mode=PUBLIC, now=NOW)
    with pytest.raises(vault_reads.EntryNotFound):
        services.create_wallet_check(other.pk, mode=PUBLIC, now=NOW, balance="0")
    with pytest.raises(selectors.WalletCheckNotFound):
        selectors.get_wallet_check(c_on_other.pk, mode=PUBLIC)
    with pytest.raises(selectors.WalletCheckNotFound):
        checks.check_detail(c_on_other.pk, mode=PUBLIC)
    assert other.pk not in checks.latest_results([other.pk], mode=PUBLIC)

    vault.purge_entry(other.pk, mode=PUBLIC)
    assert not WalletCheck.objects.filter(pk=c_on_other.pk).exists()
