"""Unit, property and service tests for monthly category budgets."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import UTC, date, datetime
from uuid import UUID

import pytest
from django.db import IntegrityError, transaction
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.finance import budgets, selectors, services
from apps.finance.budgets import BudgetState
from apps.finance.models import Budget, CategoryFlow, LedgerFlow
from apps.finance.tests.factories import (
    NOW,
    PRIVATE,
    PUBLIC,
    book,
    currency_id,
    make_category,
    make_wallet,
    transfer,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id
from shared.money import AMOUNT_LIMIT

pytestmark = pytest.mark.django_db

DEC = date(2026, 12, 1)
NOV = date(2026, 11, 1)
JAN = date(2027, 1, 1)
FEB = date(2027, 2, 1)
MAR = date(2027, 3, 1)
APR = date(2027, 4, 1)
NEXT_DEC = date(2027, 12, 1)
THIRTEEN_AHEAD = date(2028, 1, 1)
START = date(2026, 1, 1)

# --- Pure model for Hypothesis property testing of `amount_for` ----------------------------


@dataclass
class _FakeRow:
    month: date
    amount: int | None
    month_amount: int | None


_MONTHS = [date(2026, m, 1) for m in range(1, 13)] + [date(2027, m, 1) for m in range(1, 7)]
_OP_STRATEGY = st.tuples(
    st.integers(min_value=0, max_value=len(_MONTHS) - 1),
    st.one_of(st.none(), st.integers(min_value=1, max_value=10_000_000)),
    st.booleans(),
)


@settings(max_examples=200)
@given(ops=st.lists(_OP_STRATEGY, min_size=0, max_size=30))
def test_amount_for_matches_hand_worked_month_list(
    ops: list[tuple[int, int | None, bool]],
) -> None:
    """Property test: any sequence of 'from here on' and 'only this month' edits matches an
    explicit per-month array, and an edit never alters any month before it."""
    rows_by_month: dict[date, _FakeRow] = {}
    # Reference model: for each month, (effective_amount, has_own_row).
    expected: list[int | None] = [None] * len(_MONTHS)
    touched: list[bool] = [False] * len(_MONTHS)

    for idx, new_val, only_this_month in ops:
        month = _MONTHS[idx]
        before_prefix = expected[:idx]
        current = budgets.amount_for(rows_by_month.values(), month)
        assert current == expected[idx]

        if new_val != current:
            stored = 0 if new_val is None else new_val
            existing = rows_by_month.get(month)
            if only_this_month:
                if existing is None:
                    rows_by_month[month] = _FakeRow(month=month, amount=None, month_amount=stored)
                else:
                    existing.month_amount = stored
                expected[idx] = new_val
                touched[idx] = True
            else:
                rows_by_month[month] = _FakeRow(month=month, amount=stored, month_amount=None)
                touched[idx] = True
                # From `idx` onward: stop carrying over at the first later month with its own
                # `amount`, skipping over any later month whose own `month_amount` overrides it.
                for later in range(idx, len(_MONTHS)):
                    later_row = rows_by_month.get(_MONTHS[later])
                    if later > idx and later_row is not None and later_row.amount is not None:
                        break
                    if later > idx and later_row is not None and later_row.month_amount is not None:
                        continue
                    expected[later] = new_val

        # What every month before the change had NEVER changes.
        assert expected[:idx] == before_prefix
        actual = [budgets.amount_for(rows_by_month.values(), m) for m in _MONTHS]
        assert actual[:idx] == before_prefix
        assert actual == expected


# --- `set_budgets` temporal rules ----------------------------------------------------------


def _set(
    amounts: dict[UUID, str | None],
    *,
    month: date = DEC,
    currency: UUID | None = None,
    only_this_month: bool = False,
    now: datetime = NOW,
) -> services.SavedBudgets:
    return services.set_budgets(
        mode=PUBLIC,
        now=now,
        month=month,
        currency_id=currency or currency_id("VND"),
        amounts=amounts,
        only_this_month=only_this_month,
    )


def _effective(
    cat_id: UUID, month: date, *, currency: UUID | None = None
) -> tuple[int | None, bool]:
    rows = list(
        selectors.budget_rows(mode=PUBLIC).filter(
            category_id=cat_id, currency_id=currency or currency_id("VND")
        )
    )
    return budgets.budget_for(rows, month)


def test_set_alone_on_a_month_that_starts_an_amount_keeps_months_after() -> None:
    food = make_category("Ăn uống")
    _set({food.pk: "3000000"}, month=DEC)
    _set({food.pk: "5000000"}, month=DEC, only_this_month=True)

    assert _effective(food.pk, DEC) == (5_000_000, True)
    assert _effective(food.pk, JAN) == (3_000_000, False)
    assert _effective(food.pk, FEB) == (3_000_000, False)


def test_set_alone_in_middle_twice_then_from_here_on() -> None:
    gift = make_category("Quà tặng")
    _set({gift.pk: "1000000"}, month=DEC)
    _set({gift.pk: "5000000"}, month=FEB, only_this_month=True)
    assert _effective(gift.pk, JAN) == (1_000_000, False)
    assert _effective(gift.pk, FEB) == (5_000_000, True)
    assert _effective(gift.pk, MAR) == (1_000_000, False)

    # Set alone a second time on February.
    _set({gift.pk: "4500000"}, month=FEB, only_this_month=True)
    assert _effective(gift.pk, FEB) == (4_500_000, True)
    assert _effective(gift.pk, MAR) == (1_000_000, False)

    # Then switch February to "từ tháng này trở đi".
    _set({gift.pk: "2000000"}, month=FEB, only_this_month=False)
    assert _effective(gift.pk, JAN) == (1_000_000, False)
    assert _effective(gift.pk, FEB) == (2_000_000, False)
    assert _effective(gift.pk, MAR) == (2_000_000, False)


def test_emptied_alone_and_emptied_from_here_on_then_set_again() -> None:
    food = make_category("Ăn uống")
    _set({food.pk: "3000000"}, month=DEC)

    # Emptied alone in February: March still keeps 3M.
    _set({food.pk: None}, month=FEB, only_this_month=True)
    assert _effective(food.pk, JAN) == (3_000_000, False)
    assert _effective(food.pk, FEB) == (None, True)
    assert _effective(food.pk, MAR) == (3_000_000, False)

    # Emptied from March onward: March and April have no budget.
    _set({food.pk: ""}, month=MAR, only_this_month=False)
    assert _effective(food.pk, FEB) == (None, True)
    assert _effective(food.pk, MAR) == (None, False)
    assert _effective(food.pk, APR) == (None, False)

    # Set again in April.
    _set({food.pk: "2500000"}, month=APR, only_this_month=False)
    assert _effective(food.pk, MAR) == (None, False)
    assert _effective(food.pk, APR) == (2_500_000, False)


def test_two_months_alone_side_by_side() -> None:
    gift = make_category("Quà tặng")
    _set({gift.pk: "1000000"}, month=DEC)
    _set({gift.pk: "5000000"}, month=FEB, only_this_month=True)
    _set({gift.pk: "4000000"}, month=MAR, only_this_month=True)

    assert _effective(gift.pk, JAN) == (1_000_000, False)
    assert _effective(gift.pk, FEB) == (5_000_000, True)
    assert _effective(gift.pk, MAR) == (4_000_000, True)
    assert _effective(gift.pk, APR) == (1_000_000, False)


def test_unchanged_box_is_never_touched_while_another_changes_the_other_way() -> None:
    food = make_category("Ăn uống")
    gift = make_category("Quà tặng")
    _set({food.pk: "3000000", gift.pk: "1000000"}, month=DEC)
    _set({gift.pk: "5000000"}, month=FEB, only_this_month=True)
    gift_row_before = Budget.objects.get(category=gift, month=FEB)

    # In Feb, send gift unchanged ("5000000") while changing food "từ tháng này trở đi".
    result = _set({food.pk: "3500000", gift.pk: "5000000"}, month=FEB, only_this_month=False)
    assert result.changed == 1
    gift_row_after = Budget.objects.get(category=gift, month=FEB)
    assert gift_row_after.rev == gift_row_before.rev
    assert _effective(gift.pk, FEB) == (5_000_000, True)
    assert _effective(gift.pk, MAR) == (1_000_000, False)
    assert _effective(food.pk, FEB) == (3_500_000, False)
    assert _effective(food.pk, MAR) == (3_500_000, False)

    # Sending everything unchanged writes nothing and produces zero outbox rows.
    outbox_before = SyncChange.objects.count()
    unchanged = _set({food.pk: "3500000", gift.pk: "5000000"}, month=FEB, only_this_month=False)
    assert unchanged == services.SavedBudgets(changed=0, kept=())
    assert SyncChange.objects.count() == outbox_before


def test_month_twelve_ahead_is_allowed_and_kept_lists_first_later_month_once_per_category() -> None:
    gift = make_category("Quà tặng")
    travel = make_category("Đi lại")

    # 12 months ahead from Dec 2026 is Dec 2027.
    _set({gift.pk: "7000000"}, month=NEXT_DEC)
    assert _effective(gift.pk, NEXT_DEC) == (7_000_000, False)

    # Two later months set for gift (Feb alone, Dec from-here); one later month for travel (Mar).
    _set({gift.pk: "5000000"}, month=FEB, only_this_month=True)
    _set({travel.pk: "800000"}, month=MAR, only_this_month=False)

    # Changing both in Jan "từ tháng này trở đi": kept names each category once, first month.
    saved = _set({gift.pk: "1000000", travel.pk: "500000"}, month=JAN, only_this_month=False)
    assert saved.changed == 2
    assert [(k.category_id, k.month) for k in saved.kept] == [(travel.pk, MAR), (gift.pk, FEB)]

    # Changing "chỉ tháng này" reports no kept later months.
    alone = _set({gift.pk: "1200000"}, month=JAN, only_this_month=True)
    assert alone.changed == 1
    assert alone.kept == ()


# --- Refusals & USD cents ------------------------------------------------------------------


def test_refused_months_categories_amounts_and_all_or_nothing() -> None:
    food = make_category("Ăn uống")
    other = make_category("Đi lại")
    extra = make_category("Nhà ở")
    salary = make_category("Lương", flow=CategoryFlow.INCOME)
    vnd = currency_id("VND")
    usd = currency_id("USD")

    # Refused months: last month, 13 ahead, non-first day.
    for bad_month in (NOV, THIRTEEN_AHEAD, date(2026, 12, 15)):
        with pytest.raises(services.InvalidBudgetMonth) as exc_info:
            _set({food.pk: "1000000"}, month=bad_month)
        assert (
            exc_info.value.public_message == "Ngân sách chỉ đặt được cho tháng này và 12 tháng tới."
        )

    # Thu category.
    with pytest.raises(services.BudgetCategoryNotExpense) as thu_exc:
        _set({salary.pk: "1000000"})
    assert thu_exc.value.public_message == "Chỉ danh mục Chi mới đặt được ngân sách."

    # Missing category / missing currency.
    with pytest.raises(selectors.CategoryNotFound):
        _set({new_id(): "1000000"})
    with pytest.raises(vault_reads.ReferenceNotFound):
        _set({food.pk: "1000000"}, currency=new_id())

    # Refused VND amounts.
    for bad_amount in ("0", "-1", "3.000.000", "3 000 000", "1000.5", "abc"):
        with pytest.raises(services.InvalidBudgetAmount) as amt_exc:
            _set({food.pk: bad_amount}, currency=vnd)
        assert amt_exc.value.public_message == (
            "Ngân sách là số dương, ví dụ 3000000, hoặc để trống. "
            "Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ."
        )

    # Too large.
    with pytest.raises(services.FinanceAmountOutOfRange) as big_exc:
        _set({food.pk: str(10**15)}, currency=vnd)
    assert big_exc.value.public_message == "Số tiền quá lớn."

    # One bad among three good writes nothing (no Budget rows, no outbox rows).
    bad_cat = make_category("Hỏng")
    outbox_before = SyncChange.objects.count()
    with pytest.raises(services.InvalidBudgetAmount):
        _set({food.pk: "1000000", other.pk: "500000", extra.pk: "2000000", bad_cat.pk: "0"})
    assert not Budget.objects.exists()
    assert SyncChange.objects.count() == outbox_before

    # USD with cents works; 3 decimal places refused.
    _set({food.pk: "12.34"}, currency=usd)
    assert _effective(food.pk, DEC, currency=usd) == (1234, False)
    with pytest.raises(services.InvalidBudgetAmount):
        _set({food.pk: "12.345"}, currency=usd)


# --- Spent, thresholds, wording, totals and home page passed_budgets -----------------------


def test_budget_page_spent_rules_children_trashed_currency_and_month_bounds() -> None:
    vnd = currency_id("VND")
    usd = currency_id("USD")
    cash = make_wallet("Tiền mặt", currency_id=vnd, opened_on=START)
    other_vnd = make_wallet("Ngân hàng", currency_id=vnd, opened_on=START)
    usd_wallet = make_wallet("Ví USD", currency_id=usd, opened_on=START)
    trashed = make_wallet("Ví rác", currency_id=vnd, opened_on=START)

    food = make_category("Ăn uống")
    coffee = make_category("Cà phê", parent_id=food.pk)
    salary = make_category("Lương", flow=CategoryFlow.INCOME)

    # Direct on top ("Chung") on first day + child on last day of Nov and Dec.
    dec_end_now = datetime(2026, 12, 31, 12, tzinfo=UTC)
    book(cash, food, "400000", occurred_on=date(2026, 12, 1))  # first day of Dec
    services.create_ledger_entry(
        mode=PRIVATE,
        now=dec_end_now,
        flow=LedgerFlow.EXPENSE,
        wallet_id=cash.pk,
        category_id=coffee.pk,
        amount="600000",
        occurred_on=date(2026, 12, 31),
        note="cuối tháng",
    )  # last day of Dec
    book(cash, food, "250000", occurred_on=date(2026, 11, 30))  # last day of Nov -> spent_before
    book(cash, coffee, "50000", occurred_on=date(2026, 11, 1))  # first day of Nov -> spent_before
    book(cash, food, "999999", occurred_on=date(2026, 10, 31))  # Oct -> neither
    # Income, transfer, another currency, trashed wallet: all excluded from VND spent.
    book(cash, salary, "5000000", occurred_on=date(2026, 12, 5))
    transfer(cash, other_vnd, "1000000", occurred_on=date(2026, 12, 6))
    book(usd_wallet, food, "20.00", occurred_on=date(2026, 12, 7))
    # Simulate an entry on a trashed wallet (received from peer).
    from apps.finance.tests.factories import receive_ledger_entry

    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=trashed,
        amount=777_000,
        occurred_on=date(2026, 12, 8),
        category=coffee,
    )

    _set({food.pk: "3000000", coffee.pk: "500000"}, month=DEC, currency=vnd)

    page = budgets.budget_page(mode=PUBLIC, month=DEC, currency_id=vnd)
    by_id = {line.category_id: line for line in page.lines}

    # Top category includes direct ("Chung") + child.
    assert by_id[food.pk].spent == 1_000_000
    assert by_id[food.pk].spent_before == 300_000
    assert by_id[food.pk].amount == 3_000_000
    assert by_id[food.pk].left == 2_000_000
    assert by_id[food.pk].state is BudgetState.OK

    # Child has only its own spending.
    assert by_id[coffee.pk].spent == 600_000
    assert by_id[coffee.pk].spent_before == 50_000
    assert by_id[coffee.pk].amount == 500_000
    assert by_id[coffee.pk].left == -100_000
    assert by_id[coffee.pk].state is BudgetState.OVER


@pytest.mark.parametrize(
    ("spent", "amount", "expected_state", "expected_page", "expected_notice"),
    [
        (799, 1000, BudgetState.OK, "Còn 201", None),
        (
            800,
            1000,
            BudgetState.LOW,
            "Sắp hết, còn 200",
            "Ăn uống tháng 12/2026: đã chi 800 trên 1 000 VND, còn 200.",
        ),
        (
            999,
            1000,
            BudgetState.LOW,
            "Sắp hết, còn 1",
            "Ăn uống tháng 12/2026: đã chi 999 trên 1 000 VND, còn 1.",
        ),
        (
            1000,
            1000,
            BudgetState.USED_UP,
            "Vừa hết",
            "Ăn uống tháng 12/2026: đã chi 1 000 trên 1 000 VND, vừa hết.",
        ),
        (
            1001,
            1000,
            BudgetState.OVER,
            "Vượt 1",
            "Ăn uống tháng 12/2026: đã chi 1 001 trên 1 000 VND, vượt 1.",
        ),
    ],
)
def test_budget_thresholds_and_exact_wordings(
    spent: int,
    amount: int,
    expected_state: BudgetState,
    expected_page: str,
    expected_notice: str | None,
) -> None:
    state = budgets.budget_state(spent, amount)
    assert state is expected_state
    left = amount - spent
    assert budgets.budget_status_text(state, left, minor_units=0) == expected_page
    assert (
        budgets.budget_notice_text(
            category_name="Ăn uống",
            month=DEC,
            spent=spent,
            amount=amount,
            left=left,
            state=state,
            minor_units=0,
            code="VND",
        )
        == expected_notice
    )


def test_budget_total_top_only_child_only_and_both() -> None:
    vnd = currency_id("VND")
    cash = make_wallet("Tiền mặt", currency_id=vnd, opened_on=START)
    food = make_category("Ăn uống")
    coffee = make_category("Cà phê", parent_id=food.pk)
    snack = make_category("Ăn vặt", parent_id=food.pk)

    book(cash, food, "400000", occurred_on=date(2026, 12, 2))
    book(cash, coffee, "600000", occurred_on=date(2026, 12, 3))
    book(cash, snack, "100000", occurred_on=date(2026, 12, 4))

    # No budget at all.
    empty = budgets.budget_page(mode=PUBLIC, month=DEC, currency_id=vnd)
    assert empty.total == budgets.BudgetTotal(None, 0, None, None, 0)

    # Child only: total counts only coffee's budget and spending (not food's direct 400k or snack).
    _set({coffee.pk: "1000000"}, month=DEC)
    child_only = budgets.budget_page(mode=PUBLIC, month=DEC, currency_id=vnd)
    assert child_only.total == budgets.BudgetTotal(1_000_000, 600_000, 400_000, BudgetState.OK, 0)

    # Top AND child both have budgets: total counts top only (no double counting).
    _set({food.pk: "3000000"}, month=DEC)
    both = budgets.budget_page(mode=PUBLIC, month=DEC, currency_id=vnd)
    assert both.total == budgets.BudgetTotal(3_000_000, 1_100_000, 1_900_000, BudgetState.OK, 0)

    # Top only (clear child budget): still top's total.
    _set({coffee.pk: None}, month=DEC)
    top_only = budgets.budget_page(mode=PUBLIC, month=DEC, currency_id=vnd)
    assert top_only.total == budgets.BudgetTotal(3_000_000, 1_100_000, 1_900_000, BudgetState.OK, 0)


def test_passed_budgets_ordering_cap_and_no_amount() -> None:
    vnd = currency_id("VND")
    usd = currency_id("USD")
    vnd_wallet = make_wallet("Tiền mặt", currency_id=vnd, opened_on=START)
    usd_wallet = make_wallet("Ví USD", currency_id=usd, opened_on=START)

    assert budgets.passed_budgets(mode=PUBLIC, month=DEC).names == ()
    assert budgets.passed_budgets_text(()) is None

    cats = [make_category(f"Mục {i}") for i in range(1, 8)]
    # Make 6 over in VND and 1 over in USD (and 1 exactly at 100%, which is NOT passed).
    exact = make_category("Vừa khít")
    book(vnd_wallet, exact, "100000", occurred_on=date(2026, 12, 5))
    _set({exact.pk: "100000"}, month=DEC, currency=vnd)

    # Over in USD for Mục 1 (alphabetically first), and over in VND for Mục 2..7.
    book(usd_wallet, cats[0], "15.00", occurred_on=date(2026, 12, 5))
    _set({cats[0].pk: "10.00"}, month=DEC, currency=usd)

    for cat in cats[1:]:
        book(vnd_wallet, cat, "200000", occurred_on=date(2026, 12, 5))
        _set({cat.pk: "100000"}, month=DEC, currency=vnd)

    found = budgets.passed_budgets(mode=PUBLIC, month=DEC)
    # VND comes first in tree order (Mục 2..7), then USD (Mục 1); exact 100% excluded.
    assert found.names == tuple(c.name for c in [*cats[1:], cats[0]])
    assert found.first_currency_id == vnd

    one_text = budgets.passed_budgets_text(found.names[:1])
    assert one_text == f"Vượt ngân sách tháng này: {cats[1].name}."
    five_text = budgets.passed_budgets_text(found.names[:5])
    assert five_text == f"Vượt ngân sách tháng này: {', '.join(found.names[:5])}."
    seven_text = budgets.passed_budgets_text(found.names)
    assert (
        seven_text == f"Vượt ngân sách tháng này: {', '.join(found.names[:5])} và 2 danh mục khác."
    )
    assert "100" not in seven_text
    assert "200" not in seven_text


def test_tree_order_places_late_sorting_child_before_next_top_category_in_kept_and_home() -> None:
    vnd = currency_id("VND")
    cash = make_wallet("Tiền mặt", currency_id=vnd, opened_on=START)
    food = make_category("Ăn uống")
    xoi = make_category("Xôi", parent_id=food.pk)  # sorts after "Đi lại" alphabetically
    travel = make_category("Đi lại")

    _set({xoi.pk: "100000", travel.pk: "100000"}, month=FEB, only_this_month=True)
    saved = _set({xoi.pk: "200000", travel.pk: "200000"}, month=JAN, only_this_month=False)
    assert [(item.category_id, item.category_name, item.month) for item in saved.kept] == [
        (xoi.pk, f"{food.name} \u203a {xoi.name}", FEB),
        (travel.pk, travel.name, FEB),
    ]

    book(cash, xoi, "300000", occurred_on=date(2026, 12, 5))
    book(cash, travel, "300000", occurred_on=date(2026, 12, 5))
    _set({xoi.pk: "100000", travel.pk: "100000"}, month=DEC)
    passed = budgets.passed_budgets(mode=PUBLIC, month=DEC)
    assert passed.names == (f"{food.name} \u203a {xoi.name}", travel.name)


@pytest.mark.parametrize(
    "kwargs",
    [
        {"month": DEC, "amount": -1, "month_amount": None},
        {"month": DEC, "amount": None, "month_amount": -1},
        {"month": DEC, "amount": AMOUNT_LIMIT, "month_amount": None},
        {"month": DEC, "amount": None, "month_amount": AMOUNT_LIMIT},
        {"month": DEC, "amount": None, "month_amount": None},
        {"month": date(2026, 12, 15), "amount": 100, "month_amount": None},
        {"month": date(1899, 12, 1), "amount": 100, "month_amount": None},
        {"month": date(2101, 1, 1), "amount": 100, "month_amount": None},
    ],
)
def test_budget_database_constraints_guard_direct_writes(kwargs: dict[str, object]) -> None:
    cat = make_category("Ràng buộc")
    vnd = currency_id("VND")
    with pytest.raises(IntegrityError), transaction.atomic():
        Budget.objects.create(category=cat, currency_id=vnd, **kwargs)


def test_budget_database_unique_constraint_guards_duplicate_month() -> None:
    cat = make_category("Trùng tháng")
    vnd = currency_id("VND")
    Budget.objects.create(category=cat, currency_id=vnd, month=DEC, amount=100_000)
    with pytest.raises(IntegrityError), transaction.atomic():
        Budget.objects.create(category=cat, currency_id=vnd, month=DEC, month_amount=200_000)
