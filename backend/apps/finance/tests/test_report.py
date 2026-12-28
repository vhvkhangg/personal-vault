from datetime import UTC, date, datetime, timedelta

import pytest
from django.db import transaction
from django.utils import timezone
from hypothesis import given, settings
from hypothesis import strategies as st
from pytest_django.fixtures import DjangoAssertNumQueries

from apps.finance import periods, reports, selectors, services
from apps.finance.models import Category, CategoryFlow, LedgerFlow, Wallet, WalletType
from apps.finance.periods import Period, PeriodKind
from apps.finance.tests.factories import (
    MARK,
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

DEC, NOV = date(2026, 12, 1), date(2026, 11, 1)
DEC_PERIOD = Period(PeriodKind.MONTH, date(2026, 12, 1), date(2026, 12, 31))
NOV_PERIOD = Period(PeriodKind.MONTH, date(2026, 11, 1), date(2026, 11, 30))
TODAY = date(2026, 12, 13)


@pytest.mark.django_db
def test_totals_use_each_currency_and_exclude_both_kinds_of_transfer() -> None:
    usd = make_wallet("USD", opened_on=NOV, currency_id=currency_id("USD"))
    vnd = make_wallet("VND", opened_on=NOV)
    other = make_wallet("Ví khác", opened_on=NOV)
    income = make_category("Lương", flow=CategoryFlow.INCOME)
    expense = make_category("Phí")
    book(vnd, income, "20000000", occurred_on=DEC)
    book(vnd, expense, "4500000", occurred_on=DEC)
    book(usd, income, "4.56", occurred_on=DEC)
    book(usd, expense, "7.00", occurred_on=DEC)
    transfer(vnd, other, "2000000", occurred_on=DEC)
    transfer(usd, vnd, "100.12", to_amount="2543048", occurred_on=DEC)

    vnd_block, usd_block = reports.report(mode=PRIVATE, period=DEC_PERIOD, today=TODAY).currencies
    assert (vnd_block.code, usd_block.code) == ("VND", "USD")
    assert vnd_block.totals == reports.PeriodTotals(
        DEC_PERIOD.first, DEC_PERIOD.last, 20_000_000, 4_500_000, 15_500_000
    )
    assert usd_block.totals == reports.PeriodTotals(
        DEC_PERIOD.first, DEC_PERIOD.last, 456, 700, -244
    )
    assert next(row for row in vnd_block.wallets if row.wallet_id == vnd.pk).transfer_in == 2543048
    assert usd_block.wallets[0].transfer_out == 10012


@pytest.mark.django_db
def test_categories_roll_up_sort_and_split_by_flow() -> None:
    wallet = make_wallet(opened_on=NOV)
    food = make_category("Ăn uống")
    cafe = make_category("Cà phê", parent_id=food.pk)
    lunch = make_category("Bữa trưa", parent_id=food.pk)
    dinner = make_category("Ăn tối", parent_id=food.pk)
    housing = make_category("Nhà ở")
    hotel = make_category("Khách sạn", parent_id=housing.pk)
    film = make_category("Chiếu phim")
    trip = make_category("Du lịch")
    make_category("Không có giao dịch")
    income = make_category("Lương", flow=CategoryFlow.INCOME)
    for category, amount in (
        (food, "900"), (cafe, "300"), (dinner, "200"), (lunch, "200"),
        (hotel, "3000"), (trip, "400"), (film, "400"), (income, "20000"),
    ):  # fmt: skip
        book(wallet, category, amount, occurred_on=DEC)

    (block,) = reports.report(mode=PRIVATE, period=DEC_PERIOD, today=TODAY).currencies
    assert [row.category_id for row in block.expense] == [housing.pk, food.pk, film.pk, trip.pk]
    house, food_line, *_ = block.expense
    assert [row.category_id for row in house.children] == [hotel.pk]
    assert (food_line.amount, food_line.share) == (1600, "30%")
    assert [(row.category_id, row.name, row.amount, row.share) for row in food_line.children] == [
        (None, "Chung", 900, "17%"),
        (cafe.pk, cafe.name, 300, "6%"),
        (dinner.pk, dinner.name, 200, "4%"),
        (lunch.pk, lunch.name, 200, "4%"),
    ]
    assert block.income == (reports.CategoryLine(income.pk, income.name, 20000, "100%", ()),)


@pytest.mark.parametrize(
    ("part", "whole", "expected"),
    [
        (1, 3, "33%"),
        (2, 3, "67%"),
        (1, 200, "1%"),
        (1, 1000, "< 1%"),
        (0, 3, "0%"),
        (0, 0, "0%"),
    ],
)
def test_share_is_rounded_half_up(part: int, whole: int, expected: str) -> None:
    assert reports.share_text(part, whole) == expected


@pytest.mark.django_db
def test_wallets_use_opening_dates_month_boundaries_list_order_and_column_sums() -> None:
    jan = date(2027, 1, 1)
    jan_clock = datetime(2027, 1, 2, tzinfo=UTC)
    cash = make_wallet("C tiền mặt", opened_on=NOV, opening_balance="1500")
    bank = make_wallet(
        "B ngân hàng", opened_on=TODAY, opening_balance="5000",
        wallet_type=WalletType.BANK,
    )  # fmt: skip
    empty = make_wallet("Ẩn khi đóng", opened_on=NOV, opening_balance="0")
    settled = make_wallet("Đã dùng", opened_on=NOV, opening_balance="50")
    reserve = make_wallet("Còn dư", opened_on=NOV, opening_balance="100")
    earlier = make_wallet("A tiền mặt", opened_on=DEC, opening_balance="0")
    end_of_month = make_wallet(
        "Z cuối tháng", now=jan_clock, opened_on=date(2026, 12, 31), opening_balance="0"
    )
    make_wallet("Mở sau", now=jan_clock, opened_on=jan, opening_balance="1234")
    income = make_category("Thu", flow=CategoryFlow.INCOME)
    expense = make_category("Chi")
    book(cash, income, "300", occurred_on=date(2026, 11, 30))
    book(cash, income, "200", occurred_on=DEC)
    book(cash, expense, "1200", occurred_on=DEC)
    book(settled, expense, "50", occurred_on=DEC)
    transfer(bank, cash, "2000", occurred_on=TODAY)
    for wallet in (empty, reserve, settled):
        services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"closed": True})

    (block,) = reports.report(mode=PRIVATE, period=DEC_PERIOD, today=TODAY).currencies
    assert [line.wallet_id for line in block.wallets] == [
        earlier.pk, cash.pk, end_of_month.pk, bank.pk, reserve.pk, settled.pk,
    ]  # fmt: skip
    _, cash_line, _, bank_line, _, settled_line = block.wallets
    assert cash_line == reports.WalletLine(
        cash.pk, f"C tiền mặt {MARK}", 1800, 200, 1200, 2000, 0, 2800
    )
    assert (bank_line.start, bank_line.transfer_out, bank_line.end) == (5000, 2000, 3000)
    assert settled_line.end == 0
    for line in block.wallets:
        assert line.wallet_id is not None
        assert line.end == selectors.get_wallet(line.wallet_id, mode=PRIVATE).balance
    assert block.wallet_total == reports.WalletLine(None, "Tổng", 6950, 200, 1250, 2000, 2000, 5900)
    (prior,) = reports.report(mode=PRIVATE, period=NOV_PERIOD, today=TODAY).currencies
    assert [(line.wallet_id, line.end) for line in prior.wallets] == [
        (cash.pk, 1800),
        (reserve.pk, 100),
        (settled.pk, 50),
    ]


@pytest.mark.django_db
def test_history_is_newest_first_fills_gaps_and_crosses_the_year() -> None:
    wallet = make_wallet(opened_on=date(2025, 2, 1))
    expense = make_category()
    chosen = Period(PeriodKind.MONTH, date(2026, 2, 1), date(2026, 2, 28))
    book(wallet, expense, "9", occurred_on=date(2025, 2, 28))
    book(wallet, expense, "11", occurred_on=date(2025, 12, 31))
    book(wallet, expense, "21", occurred_on=date(2026, 2, 28))
    book(wallet, expense, "22", occurred_on=date(2026, 3, 1))

    (block,) = reports.report(mode=PRIVATE, period=chosen, today=TODAY).currencies
    expected_rows = chosen.rows(today=TODAY)
    expected_expense = {date(2026, 2, 1): 21, date(2025, 12, 1): 11}
    assert block.rows == tuple(
        reports.PeriodTotals(
            row.first,
            row.last,
            0,
            expected_expense.get(row.first, 0),
            -expected_expense.get(row.first, 0),
        )
        for row in expected_rows
    )


@pytest.mark.django_db
def test_report_for_week_months_and_year_matches_manual_totals_and_boundaries() -> None:
    clock_2027 = datetime(2027, 1, 10, tzinfo=UTC)
    today = date(2027, 1, 10)
    wallet = make_wallet("Ví chính", opened_on=date(2025, 1, 1), opening_balance="1000")
    opened_inside = make_wallet(
        "Ví mới", now=clock_2027, opened_on=date(2026, 12, 29), opening_balance="500"
    )
    food = make_category("Ăn uống")
    coffee = make_category("Cà phê", parent_id=food.pk)
    salary = make_category("Lương", flow=CategoryFlow.INCOME)

    def add(w: Wallet, cat: Category, amount: str, day: date) -> None:
        services.create_ledger_entry(
            mode=PRIVATE,
            now=clock_2027,
            flow=LedgerFlow(cat.flow),
            wallet_id=w.pk,
            category_id=cat.pk,
            amount=amount,
            occurred_on=day,
            note=MARK,
        )

    # Entries at every period boundary (day before, first day, last day, day after).
    add(wallet, food, "100", date(2025, 12, 31))  # day before 2026
    add(wallet, food, "200", date(2026, 1, 1))  # first day of 2026
    add(wallet, food, "50", date(2026, 6, 30))  # day before 07/2026..12/2026
    add(wallet, food, "100", date(2026, 7, 1))  # first day of 07/2026..12/2026
    add(wallet, salary, "5000", date(2026, 7, 15))
    add(wallet, food, "300", date(2026, 12, 27))  # day before week
    add(wallet, food, "400", date(2026, 12, 28))  # first day of week
    add(opened_inside, coffee, "150", date(2026, 12, 31))  # last day of 2026, months & inside week
    add(wallet, food, "80", date(2027, 1, 1))  # day after 2026 and 07/2026..12/2026; inside week
    add(wallet, salary, "700", date(2027, 1, 3))  # last day of week
    add(wallet, food, "999", date(2027, 1, 4))  # day after week
    services.create_ledger_entry(
        mode=PRIVATE,
        now=clock_2027,
        flow=LedgerFlow.TRANSFER,
        wallet_id=wallet.pk,
        to_wallet_id=opened_inside.pk,
        amount="250",
        occurred_on=date(2026, 12, 30),
        note=MARK,
    )

    # 1. Week across year end (2026-12-28..2027-01-03)
    week = Period(PeriodKind.WEEK, date(2026, 12, 28), date(2027, 1, 3))
    (w_block,) = reports.report(mode=PRIVATE, period=week, today=today).currencies
    assert w_block.totals == reports.PeriodTotals(week.first, week.last, 700, 630, 70)
    assert len(w_block.rows) == 12
    assert w_block.rows[0] == reports.PeriodTotals(week.first, week.last, 700, 630, 70)
    assert w_block.rows[1] == reports.PeriodTotals(
        date(2026, 12, 21), date(2026, 12, 27), 0, 300, -300
    )
    assert w_block.expense == (
        reports.CategoryLine(
            food.pk,
            food.name,
            630,
            "100%",
            (
                reports.CategoryLine(None, "Chung", 480, "76%", ()),
                reports.CategoryLine(coffee.pk, coffee.name, 150, "24%", ()),
            ),
        ),
    )
    assert w_block.income == (reports.CategoryLine(salary.pk, salary.name, 700, "100%", ()),)
    # Wallet opened inside period starts at opening_balance (500);
    # existing wallet starts at previous period end.
    prev_week = week.previous(today=today)
    assert prev_week is not None
    (prev_w_block,) = reports.report(mode=PRIVATE, period=prev_week, today=today).currencies
    prev_main = next(row for row in prev_w_block.wallets if row.wallet_id == wallet.pk)
    assert w_block.wallets == (
        reports.WalletLine(wallet.pk, f"Ví chính {MARK}", 5250, 700, 480, 0, 250, 5220),
        reports.WalletLine(opened_inside.pk, f"Ví mới {MARK}", 500, 0, 150, 250, 0, 600),
    )
    assert w_block.wallets[0].start == prev_main.end
    assert w_block.wallet_total == reports.WalletLine(None, "Tổng", 5750, 700, 630, 250, 250, 5820)

    # 2. Current week containing today: end balance equals wallet list balance
    this_week = periods.default_period(PeriodKind.WEEK, today=today)
    (tw_block,) = reports.report(mode=PRIVATE, period=this_week, today=today).currencies
    for line in tw_block.wallets:
        assert line.wallet_id is not None
        assert line.end == selectors.get_wallet(line.wallet_id, mode=PRIVATE).balance

    # 3. Several months (07/2026 to 12/2026): 2026-06-30 & 2027-01-01 out, 07-01 & 12-31 in
    span = Period(PeriodKind.MONTHS, date(2026, 7, 1), date(2026, 12, 31))
    (m_block,) = reports.report(mode=PRIVATE, period=span, today=today).currencies
    assert m_block.totals == reports.PeriodTotals(span.first, span.last, 5000, 950, 4050)
    assert len(m_block.rows) == 6
    assert sum(row.income for row in m_block.rows) == 5000
    assert sum(row.expense for row in m_block.rows) == 950
    assert m_block.expense == (
        reports.CategoryLine(
            food.pk,
            food.name,
            950,
            "100%",
            (
                reports.CategoryLine(None, "Chung", 800, "84%", ()),
                reports.CategoryLine(coffee.pk, coffee.name, 150, "16%", ()),
            ),
        ),
    )
    assert m_block.income == (reports.CategoryLine(salary.pk, salary.name, 5000, "100%", ()),)
    prev_span = span.previous(today=today)
    assert prev_span is not None
    (prev_m_block,) = reports.report(mode=PRIVATE, period=prev_span, today=today).currencies
    assert m_block.wallets == (
        reports.WalletLine(wallet.pk, f"Ví chính {MARK}", 650, 5000, 800, 0, 250, 4600),
        reports.WalletLine(opened_inside.pk, f"Ví mới {MARK}", 500, 0, 150, 250, 0, 600),
    )
    assert m_block.wallets[0].start == prev_m_block.wallets[0].end
    assert m_block.wallet_total == reports.WalletLine(None, "Tổng", 1150, 5000, 950, 250, 250, 5200)

    # Current several-months span containing today: end balance equals wallet list balance
    current_span = periods.default_period(PeriodKind.MONTHS, today=today)
    (cm_block,) = reports.report(mode=PRIVATE, period=current_span, today=today).currencies
    for line in cm_block.wallets:
        assert line.wallet_id is not None
        assert line.end == selectors.get_wallet(line.wallet_id, mode=PRIVATE).balance

    # 4. Whole past year 2026 (2025-12-31 & 2027-01-01 out; 2026-01-01 & 2026-12-31 in)
    year_2026 = Period(PeriodKind.YEAR, date(2026, 1, 1), date(2026, 12, 31))
    (y_block,) = reports.report(mode=PRIVATE, period=year_2026, today=today).currencies
    assert y_block.totals == reports.PeriodTotals(year_2026.first, year_2026.last, 5000, 1200, 3800)
    assert len(y_block.rows) == 12
    assert sum(row.income for row in y_block.rows) == y_block.totals.income
    assert sum(row.expense for row in y_block.rows) == y_block.totals.expense
    assert y_block.expense == (
        reports.CategoryLine(
            food.pk,
            food.name,
            1200,
            "100%",
            (
                reports.CategoryLine(None, "Chung", 1050, "88%", ()),
                reports.CategoryLine(coffee.pk, coffee.name, 150, "13%", ()),
            ),
        ),
    )
    assert y_block.income == (reports.CategoryLine(salary.pk, salary.name, 5000, "100%", ()),)
    prev_year = year_2026.previous(today=today)
    assert prev_year is not None
    (prev_y_block,) = reports.report(mode=PRIVATE, period=prev_year, today=today).currencies
    assert y_block.wallets == (
        reports.WalletLine(wallet.pk, f"Ví chính {MARK}", 900, 5000, 1050, 0, 250, 4600),
        reports.WalletLine(opened_inside.pk, f"Ví mới {MARK}", 500, 0, 150, 250, 0, 600),
    )
    assert y_block.wallets[0].start == prev_y_block.wallets[0].end
    assert y_block.wallet_total == reports.WalletLine(
        None, "Tổng", 1400, 5000, 1200, 250, 250, 5200
    )

    # 5. Current year 2027 (today=Jan 10): only Jan in rows, end balance equals wallet list balance
    year_2027 = Period(PeriodKind.YEAR, date(2027, 1, 1), date(2027, 12, 31))
    (y27_block,) = reports.report(mode=PRIVATE, period=year_2027, today=today).currencies
    assert y27_block.totals == reports.PeriodTotals(
        year_2027.first, year_2027.last, 700, 1079, -379
    )
    assert len(y27_block.rows) == 1
    assert y27_block.rows[0] == reports.PeriodTotals(
        date(2027, 1, 1), date(2027, 1, 31), 700, 1079, -379
    )
    for line in y27_block.wallets:
        assert line.wallet_id is not None
        assert line.end == selectors.get_wallet(line.wallet_id, mode=PRIVATE).balance


@pytest.mark.django_db
def test_closed_at_zero_currency_keeps_its_block_and_history_table() -> None:
    usd = make_wallet(
        "USD đóng", opened_on=NOV, opening_balance="10.00", currency_id=currency_id("USD")
    )
    expense = make_category("Phí USD")
    book(usd, expense, "10.00", occurred_on=date(2026, 11, 20))
    services.update_wallet(usd.pk, mode=PRIVATE, now=NOW, changes={"closed": True})

    result = reports.report(mode=PRIVATE, period=DEC_PERIOD, today=TODAY)
    assert not result.has_entries
    (block,) = result.currencies
    assert (block.code, block.minor_units) == ("USD", 2)
    assert block.wallets == ()
    assert block.totals == reports.PeriodTotals(DEC_PERIOD.first, DEC_PERIOD.last, 0, 0, 0)
    assert block.rows[0] == reports.PeriodTotals(DEC_PERIOD.first, DEC_PERIOD.last, 0, 0, 0)
    assert block.rows[1] == reports.PeriodTotals(NOV_PERIOD.first, NOV_PERIOD.last, 0, 1000, -1000)


@pytest.mark.django_db
def test_trash_omits_entries_and_both_transfer_sides_and_restore_brings_them_back() -> None:
    visible = make_wallet("Thấy", opened_on=NOV)
    hidden = make_wallet("Ẩn", opened_on=NOV, currency_id=currency_id("USD"))
    expense = make_category()
    vault.trash_entry(hidden.pk, mode=PRIVATE, now=NOW)
    receive_ledger_entry(
        flow=LedgerFlow.EXPENSE, wallet=hidden, amount=120, category=expense, occurred_on=NOV
    )
    receive_ledger_entry(
        flow=LedgerFlow.EXPENSE, wallet=hidden, amount=250, category=expense, occurred_on=DEC
    )
    receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=hidden,
        amount=1000,
        to_wallet=visible,
        to_amount=254000,
        occurred_on=DEC,
    )
    receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=visible,
        amount=254000,
        to_wallet=hidden,
        to_amount=1000,
        occurred_on=DEC,
    )

    (keep,) = reports.report(mode=PRIVATE, period=DEC_PERIOD, today=TODAY).currencies
    assert keep.code == "VND"
    assert keep.totals == reports.PeriodTotals(DEC_PERIOD.first, DEC_PERIOD.last, 0, 0, 0)
    assert not keep.expense
    assert not keep.income
    assert all(line.income == line.expense == line.net == 0 for line in keep.rows)
    assert keep.wallets == (
        reports.WalletLine(visible.pk, f"Thấy {MARK}", 1500000, 0, 0, 0, 0, 1500000),
    )

    vault.restore_entry(hidden.pk, mode=PRIVATE, now=NOW)
    vnd_block, usd_block = reports.report(mode=PRIVATE, period=DEC_PERIOD, today=TODAY).currencies
    assert (vnd_block.code, usd_block.code) == ("VND", "USD")
    assert usd_block.totals == reports.PeriodTotals(DEC_PERIOD.first, DEC_PERIOD.last, 0, 250, -250)
    assert usd_block.expense == (
        reports.CategoryLine(expense.pk, f"Danh mục thử {MARK}", 250, "100%", ()),
    )
    assert usd_block.wallets == (
        reports.WalletLine(hidden.pk, f"Ẩn {MARK}", 149999880, 0, 250, 1000, 1000, 149999630),
    )
    assert usd_block.rows[:2] == (
        reports.PeriodTotals(DEC_PERIOD.first, DEC_PERIOD.last, 0, 250, -250),
        reports.PeriodTotals(NOV_PERIOD.first, NOV_PERIOD.last, 0, 120, -120),
    )
    assert all(line.income == line.expense == line.net == 0 for line in usd_block.rows[2:])
    assert vnd_block.wallets == (
        reports.WalletLine(visible.pk, f"Thấy {MARK}", 1500000, 0, 0, 254000, 254000, 1500000),
    )
    _, nov_usd = reports.report(mode=PRIVATE, period=NOV_PERIOD, today=TODAY).currencies
    assert nov_usd.code == "USD"
    assert nov_usd.totals == reports.PeriodTotals(NOV_PERIOD.first, NOV_PERIOD.last, 0, 120, -120)
    assert nov_usd.wallets == (
        reports.WalletLine(hidden.pk, f"Ẩn {MARK}", 150000000, 0, 120, 0, 0, 149999880),
    )


@pytest.mark.django_db
def test_the_report_is_the_same_without_the_pin() -> None:
    wallet = make_wallet(opened_on=NOV)
    book(wallet, make_category(), "100", occurred_on=DEC)
    public = reports.report(mode=PUBLIC, period=DEC_PERIOD, today=TODAY)
    assert public.period == DEC_PERIOD
    assert public.currencies[0].totals.expense == 100
    assert public == reports.report(mode=PRIVATE, period=DEC_PERIOD, today=TODAY)


@pytest.mark.django_db
def test_query_count_stays_flat_as_entries_and_months_grow(
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    wallet = make_wallet(opened_on=date(2022, 1, 1))
    expense = make_category()
    for size in (3, 27):
        for offset in range(size):
            book(wallet, expense, "100", occurred_on=date(2026, 12, 1) - timedelta(days=offset))
        for period in (
            DEC_PERIOD,
            Period(PeriodKind.MONTHS, date(2022, 1, 1), date(2026, 12, 31)),
            Period(PeriodKind.WEEK, date(2026, 12, 7), date(2026, 12, 13)),
            Period(PeriodKind.YEAR, date(2026, 1, 1), date(2026, 12, 31)),
        ):
            with django_assert_max_num_queries(5) as queries:
                (block,) = reports.report(mode=PRIVATE, period=period, today=TODAY).currencies
            assert len(queries) == 5
            assert block.code == "VND"


@pytest.mark.django_db
@settings(max_examples=25, deadline=None)
@given(
    items=st.lists(
        st.tuples(
            st.sampled_from((LedgerFlow.INCOME, LedgerFlow.EXPENSE, LedgerFlow.TRANSFER)),
            st.integers(min_value=1, max_value=5000),
            st.dates(min_value=date(2025, 1, 1), max_value=date(2025, 12, 31)),
        ),
        min_size=1,
        max_size=15,
    )
)
def test_sum_of_a_years_rows_equals_the_year_and_excludes_transfers(
    items: list[tuple[LedgerFlow, int, date]],
) -> None:
    with transaction.atomic():
        a = make_wallet("Ví A", opened_on=date(2025, 1, 1))
        b = make_wallet("Ví B", opened_on=date(2025, 1, 1))
        income_cat = make_category("Thu", flow=CategoryFlow.INCOME)
        expense_cat = make_category("Chi", flow=CategoryFlow.EXPENSE)
        expected_in = 0
        expected_out = 0
        for flow, amount, day in items:
            if flow is LedgerFlow.TRANSFER:
                transfer(a, b, str(amount), occurred_on=day)
            elif flow is LedgerFlow.INCOME:
                book(a, income_cat, str(amount), occurred_on=day)
                expected_in += amount
            else:
                book(a, expense_cat, str(amount), occurred_on=day)
                expected_out += amount

        year = Period(PeriodKind.YEAR, date(2025, 1, 1), date(2025, 12, 31))
        (block,) = reports.report(mode=PRIVATE, period=year, today=TODAY).currencies
        assert (block.totals.income, block.totals.expense, block.totals.net) == (
            expected_in,
            expected_out,
            expected_in - expected_out,
        )
        assert sum(row.income for row in block.rows) == block.totals.income
        assert sum(row.expense for row in block.rows) == block.totals.expense
        assert sum(row.net for row in block.rows) == block.totals.net
        transaction.set_rollback(True)


def test_local_date_defaults_for_month_report() -> None:
    utc_month_end = datetime(2026, 11, 30, 18, tzinfo=UTC)
    assert timezone.localdate(NOW) == TODAY
    assert (
        periods.parse_period(PeriodKind.MONTH, {}, today=timezone.localdate(utc_month_end))
        == DEC_PERIOD
    )
