from datetime import UTC, date, datetime

import pytest
from django.utils import timezone
from pytest_django.fixtures import DjangoAssertNumQueries

from apps.finance import reports, selectors, services
from apps.finance.models import CategoryFlow, LedgerFlow, WalletType
from apps.finance.tests.factories import (
    CANARY,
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
from shared.privacy import PrivacyMode

DEC, NOV = date(2026, 12, 1), date(2026, 11, 1)
TODAY = date(2026, 12, 13)
REFUSAL = "Chọn một tháng từ 01/1900 đến tháng này."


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

    vnd_block, usd_block = reports.monthly_report(mode=PRIVATE, month=DEC).currencies
    assert (vnd_block.code, usd_block.code) == ("VND", "USD")
    assert vnd_block.totals == reports.MonthTotals(DEC, 20_000_000, 4_500_000, 15_500_000)
    assert usd_block.totals == reports.MonthTotals(DEC, 456, 700, -244)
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

    (block,) = reports.monthly_report(mode=PRIVATE, month=DEC).currencies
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
    cash = make_wallet("C tiền mặt", opened_on=NOV, opening_balance="1500")
    bank = make_wallet(
        "B ngân hàng", opened_on=TODAY, opening_balance="5000",
        wallet_type=WalletType.BANK,
    )  # fmt: skip
    empty = make_wallet("Ẩn khi đóng", opened_on=NOV, opening_balance="0")
    settled = make_wallet("Đã dùng", opened_on=NOV, opening_balance="50")
    reserve = make_wallet("Còn dư", opened_on=NOV, opening_balance="100")
    earlier = make_wallet("A tiền mặt", opened_on=DEC, opening_balance="0")
    end_of_month = make_wallet("Z cuối tháng", opened_on=date(2026, 12, 31), opening_balance="0")
    make_wallet("Mở sau", opened_on=jan, opening_balance="1234")
    income = make_category("Thu", flow=CategoryFlow.INCOME)
    expense = make_category("Chi")
    book(cash, income, "300", occurred_on=date(2026, 11, 30))
    book(cash, income, "200", occurred_on=DEC)
    book(cash, expense, "1200", occurred_on=DEC)
    book(settled, expense, "50", occurred_on=DEC)
    transfer(bank, cash, "2000", occurred_on=TODAY)
    for wallet in (empty, reserve, settled):
        services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"closed": True})

    (block,) = reports.monthly_report(mode=PRIVATE, month=DEC).currencies
    assert [line.wallet_id for line in block.wallets] == [
        earlier.pk, cash.pk, end_of_month.pk, bank.pk, reserve.pk, settled.pk,
    ]  # fmt: skip
    _, cash_line, _, bank_line, _, settled_line = block.wallets
    assert cash_line == reports.WalletLine(
        cash.pk, f"C tiền mặt {CANARY}", 1800, 200, 1200, 2000, 0, 2800
    )
    assert (bank_line.start, bank_line.transfer_out, bank_line.end) == (5000, 2000, 3000)
    assert settled_line.end == 0
    for line in block.wallets:
        assert line.wallet_id is not None
        assert line.end == selectors.get_wallet(line.wallet_id, mode=PRIVATE).balance
    assert block.wallet_total == reports.WalletLine(None, "Tổng", 6950, 200, 1250, 2000, 2000, 5900)
    (prior,) = reports.monthly_report(mode=PRIVATE, month=NOV).currencies
    assert [(line.wallet_id, line.end) for line in prior.wallets] == [
        (cash.pk, 1800),
        (reserve.pk, 100),
        (settled.pk, 50),
    ]


@pytest.mark.django_db
def test_history_is_newest_first_fills_gaps_and_crosses_the_year() -> None:
    wallet = make_wallet(opened_on=date(2025, 2, 1))
    expense = make_category()
    chosen = date(2026, 2, 1)
    book(wallet, expense, "9", occurred_on=date(2025, 2, 28))
    book(wallet, expense, "11", occurred_on=date(2025, 12, 31))
    book(wallet, expense, "21", occurred_on=date(2026, 2, 28))
    book(wallet, expense, "22", occurred_on=date(2026, 3, 1))

    (block,) = reports.monthly_report(mode=PRIVATE, month=chosen).currencies
    expected = [(chosen, 21), (date(2026, 1, 1), 0), (date(2025, 12, 1), 11)]
    expected.extend((date(2025, month, 1), 0) for month in range(11, 2, -1))
    assert block.months == tuple(
        reports.MonthTotals(month, 0, amount, -amount) for month, amount in expected
    )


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

    (keep,) = reports.monthly_report(mode=PRIVATE, month=DEC).currencies
    assert keep.code == "VND"
    assert keep.totals == reports.MonthTotals(DEC, 0, 0, 0)
    assert not keep.expense
    assert not keep.income
    assert all(line.income == line.expense == line.net == 0 for line in keep.months)
    assert keep.wallets == (
        reports.WalletLine(visible.pk, f"Thấy {CANARY}", 1500000, 0, 0, 0, 0, 1500000),
    )

    vault.restore_entry(hidden.pk, mode=PRIVATE, now=NOW)
    vnd_block, usd_block = reports.monthly_report(mode=PRIVATE, month=DEC).currencies
    assert (vnd_block.code, usd_block.code) == ("VND", "USD")
    assert usd_block.totals == reports.MonthTotals(DEC, 0, 250, -250)
    assert usd_block.expense == (
        reports.CategoryLine(expense.pk, f"Danh mục thử {CANARY}", 250, "100%", ()),
    )
    assert usd_block.wallets == (
        reports.WalletLine(hidden.pk, f"Ẩn {CANARY}", 149999880, 0, 250, 1000, 1000, 149999630),
    )
    assert usd_block.months[:2] == (
        reports.MonthTotals(DEC, 0, 250, -250),
        reports.MonthTotals(NOV, 0, 120, -120),
    )
    assert all(line.income == line.expense == line.net == 0 for line in usd_block.months[2:])
    assert vnd_block.wallets == (
        reports.WalletLine(visible.pk, f"Thấy {CANARY}", 1500000, 0, 0, 254000, 254000, 1500000),
    )
    _, nov_usd = reports.monthly_report(mode=PRIVATE, month=NOV).currencies
    assert nov_usd.code == "USD"
    assert nov_usd.totals == reports.MonthTotals(NOV, 0, 120, -120)
    assert nov_usd.wallets == (
        reports.WalletLine(hidden.pk, f"Ẩn {CANARY}", 150000000, 0, 120, 0, 0, 149999880),
    )


@pytest.mark.parametrize(
    "text",
    ["2026-13", "abc", "2027-01", "1899-12", "2026-1", " 2026-12", "\uff12\uff10\uff12\uff16-12"],
)
def test_report_month_rejects_bad_text_and_out_of_range_months(text: str) -> None:
    with pytest.raises(reports.InvalidReportMonth) as exc:
        reports.parse_report_month(text, today=TODAY)
    assert exc.value.public_message == REFUSAL


def test_report_month_defaults_to_local_month_and_accepts_inclusive_bounds() -> None:
    utc_month_end = datetime(2026, 11, 30, 18, tzinfo=UTC)
    assert timezone.localdate(NOW) == TODAY
    assert reports.parse_report_month(None, today=timezone.localdate(utc_month_end)) == DEC
    assert reports.parse_report_month("", today=TODAY) == DEC
    assert reports.parse_report_month("1900-01", today=TODAY) == date(1900, 1, 1)
    assert reports.parse_report_month("2100-12", today=date(2101, 2, 1)) == date(2100, 12, 1)
    with pytest.raises(reports.InvalidReportMonth):
        reports.parse_report_month("2101-01", today=date(2101, 2, 1))


@pytest.mark.django_db
@pytest.mark.parametrize("mode", [PUBLIC, "unrecognised"])
def test_public_and_unknown_modes_return_identical_empty_reports_without_reads(
    mode: PrivacyMode, django_assert_num_queries: DjangoAssertNumQueries
) -> None:
    before = reports.monthly_report(mode=mode, month=NOV)
    wallet = make_wallet(opened_on=NOV)
    book(wallet, make_category(), "100", occurred_on=DEC)
    with django_assert_num_queries(0):
        assert reports.monthly_report(mode=mode, month=DEC) == before
    assert not before.currencies


@pytest.mark.django_db
def test_query_count_stays_flat_as_entries_grow(
    django_assert_max_num_queries: DjangoAssertNumQueries,
) -> None:
    wallet = make_wallet(opened_on=NOV)
    expense = make_category()
    for size in (3, 27):
        for _ in range(size):
            book(wallet, expense, "100", occurred_on=DEC)
        with django_assert_max_num_queries(4) as queries:
            (block,) = reports.monthly_report(mode=PRIVATE, month=DEC).currencies
        assert len(queries) == 4
        assert block.totals.expense == (3 if size == 3 else 30) * 100
