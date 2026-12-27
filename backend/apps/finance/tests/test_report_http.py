from datetime import date, datetime
from urllib.parse import urlencode

import pytest
from django.test import Client
from pytest_django.asserts import assertContains

from apps.finance.models import CategoryFlow
from apps.finance.tests.factories import (
    MARK,
    NOW,
    book,
    currency_id,
    make_category,
    make_wallet,
    transfer,
)
from apps.vault import services as vault
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
API = "/api/ledger/report"
LEDGER = "/admin/finance/ledgerentry/"
ADMIN = f"{LEDGER}report/"
WALLETS = "/admin/finance/wallet/"
DEC, NOV = date(2026, 12, 1), date(2026, 11, 1)
REFUSAL = "Chọn một tháng từ 01/1900 đến tháng này."


class DecemberClock:
    def now(self) -> datetime:
        return NOW


@pytest.fixture(autouse=True)
def freeze_finance_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vault, "clock", DecemberClock())


@pytest.fixture
def owner() -> Client:
    return make_owner_client()  # money needs no PIN


def test_api_uses_the_report_route_and_formats_decimal_text(owner: Client) -> None:
    wallet = make_wallet("Ví USD", opened_on=NOV, currency_id=currency_id("USD"))
    expense = make_category("Phí")
    book(wallet, expense, "12.34", occurred_on=DEC)
    response = owner.get(API, {"month": "2026-12"})
    assert response.status_code == 200
    assert response.resolver_match.url_name == "get_monthly_report"
    data = response.json()
    assert data["month"] == "2026-12-01"
    (block,) = data["currencies"]
    assert set(block) == {"currency", "totals", "expense", "income", "wallets", "wallet_total",
                          "months"}  # fmt: skip
    assert block["currency"] == "USD"
    assert block["totals"] == {"income": "0.00", "expense": "12.34", "net": "-12.34"}
    assert block["expense"] == [
        {
            "category_id": str(expense.pk),
            "name": expense.name,
            "amount": "12.34",
            "share": "100%",
            "children": [],
        },
    ]
    (row,) = block["wallets"]
    assert row == {
        "wallet_id": str(wallet.pk), "name": f"Ví USD {MARK}", "start": "1500000.00",
        "income": "0.00", "expense": "12.34", "transfer_in": "0.00", "transfer_out": "0.00",
        "end": "1499987.66",
    }  # fmt: skip
    assert block["wallet_total"] == row | {"name": "Tổng", "wallet_id": None}
    assert block["months"][0] == block["totals"] | {"month": "2026-12-01"}
    assert block["months"][-1] == {
        "month": "2026-01-01", "income": "0.00", "expense": "0.00", "net": "0.00"
    }  # fmt: skip
    assert owner.get(API).json() == data


def test_the_report_and_its_bad_month_error_are_the_same_in_both_modes() -> None:
    client = make_owner_client()
    empty = client.get(API)
    assert (empty.status_code, empty.json()["currencies"]) == (200, [])
    wallet = make_wallet(opened_on=NOV)
    category = make_category()
    book(wallet, category, "100", occurred_on=DEC)
    book(wallet, category, "200", occurred_on=NOV)
    for _ in range(2):
        invalid = client.get(API, {"month": "2026-13"})
        assert invalid.status_code == 400
        assert invalid.json() == {"detail": REFUSAL}
        (prior,) = client.get(API, {"month": "2026-11"}).json()["currencies"]
        assert prior["expense"][0]["name"] == category.name
        assert prior["expense"][0]["amount"] == "200"
        assert prior["wallets"][0]["name"] == f"Ví thử {MARK}"
        unlock(client)


def _ledger_url(field: str, value: str, *, currency: str | None = None) -> str:
    params: dict[str, object] = {field: value}
    if currency is not None:
        params["currency"] = currency
    params.update({"occurred_on__year": DEC.year, "occurred_on__month": DEC.month})
    return LEDGER + "?" + urlencode(params)


def test_admin_report_walkthrough_and_ledger_filters(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=NOV)
    bank = make_wallet("Ngân hàng", opened_on=NOV)
    usd = make_wallet("USD", opened_on=DEC, currency_id=currency_id("USD"))
    salary = make_category("Lương", flow=CategoryFlow.INCOME)
    housing = make_category("Nhà ở")
    food = make_category("Ăn uống")
    coffee = make_category("Cà phê", parent_id=food.pk)
    travel = make_category("Đi lại")
    book(bank, salary, "20000000", occurred_on=DEC)
    book(bank, housing, "3000000", occurred_on=DEC)
    book(bank, travel, "300000", occurred_on=DEC)
    top_entry = book(cash, food, "900000", occurred_on=DEC)
    selected = book(cash, coffee, "300000", occurred_on=DEC)
    book(cash, coffee, "100", occurred_on=NOV)
    book(cash, salary, "100", occurred_on=NOV)
    moved = transfer(bank, cash, "2000000", occurred_on=DEC)
    expense = make_category("Phí USD")
    book(usd, expense, "12.34", occurred_on=DEC)

    for path in (LEDGER, WALLETS):
        assertContains(owner.get(path), f'<a href="{ADMIN}">Báo cáo tháng</a>', html=True)
    response = owner.get(ADMIN)
    assertContains(response, "Báo cáo tháng 12/2026")
    assertContains(response, 'type="month"')
    assertContains(response, 'max="2026-12"')
    assertContains(response, 'value="2026-12"')
    for text in (
        "Tổng quan", "Thu", "Chi", "Chênh lệch", "Chi theo danh mục", "Thu theo danh mục",
        "Danh mục", "Số tiền", "Tỷ lệ", "Chung", "Ví", "Đầu tháng", "Chuyển vào", "Chuyển ra",
        "Cuối tháng", "Tổng", "12 tháng gần đây", "Tháng", "Xem",
        "20 000 000 VND", "4 500 000 VND", "15 500 000 VND", "1 200 000 VND", "27%",
        "300 000 VND", "900 000 VND", "3 000 000 VND", "67%", "12.34 USD", expense.name,
    ):  # fmt: skip
        assertContains(response, text)
    html = response.content.decode()
    assert html.index("<h2>VND</h2>") < html.index("<h2>USD</h2>")
    cash_link = _ledger_url("wallet", str(cash.pk))
    food_link = _ledger_url("category", str(food.pk), currency="VND")
    coffee_link = _ledger_url("category", str(coffee.pk), currency="VND")
    assertContains(response, f'<a href="{cash_link}">Tiền mặt {MARK}</a>', html=True)
    assertContains(response, f'<a href="{food_link}">{food.name}</a>', html=True)
    assertContains(response, f'<a href="{coffee_link}">{coffee.name}</a>', html=True)
    (vnd, _) = response.context["report"].currencies
    cash_row = next(line for line in vnd.wallets if line.wallet_id == cash.pk)
    assert (cash_row.start, cash_row.expense, cash_row.transfer_in, cash_row.end) == (
        1500000, 1200000, 2000000, 2300000
    )  # fmt: skip
    assertContains(owner.get(WALLETS), "2 300 000 VND")
    assertContains(response, "2 300 000 VND")

    coffee_list = owner.get(coffee_link)
    assert coffee_list.status_code == 200
    assert list(coffee_list.context["cl"].result_list) == [selected]
    cash_list = owner.get(cash_link)
    assert cash_list.status_code == 200
    assert {row.pk for row in cash_list.context["cl"].result_list} == {
        selected.pk, moved.pk, top_entry.pk,
    }  # fmt: skip
    assertContains(response, '<a href="?month=2026-11">11/2026</a>', html=True)
    last_month = owner.get(ADMIN, {"month": "2026-11"})
    assertContains(last_month, "Báo cáo tháng 11/2026")
    assertContains(last_month, 'value="2026-11"')
    assertContains(last_month, "100 VND")


def test_report_category_links_and_ledger_currency_filter_keep_currencies_apart(
    owner: Client,
) -> None:
    vnd = make_wallet("Ví VND", opened_on=NOV)
    usd = make_wallet("Ví USD", opened_on=NOV, currency_id=currency_id("USD"))
    food = make_category("Ăn uống")
    coffee = make_category("Cà phê", parent_id=food.pk)
    vnd_food = book(vnd, food, "100000", occurred_on=DEC)
    vnd_coffee = book(vnd, coffee, "45000", occurred_on=DEC)
    usd_food = book(usd, food, "10.00", occurred_on=DEC)
    usd_coffee = book(usd, coffee, "4.50", occurred_on=DEC)
    usd_to_vnd = transfer(usd, vnd, "50.00", to_amount="1250000", occurred_on=DEC)

    report = owner.get(ADMIN)
    for code in ("VND", "USD"):
        assertContains(
            report,
            f'<a href="{_ledger_url("category", str(food.pk), currency=code)}">{food.name}</a>',
            html=True,
        )
        assertContains(
            report,
            f'<a href="{_ledger_url("category", str(coffee.pk), currency=code)}">{coffee.name}</a>',
            html=True,
        )

    # Both parent and child links filter by the block's currency.
    assert set(
        owner.get(_ledger_url("category", str(food.pk), currency="VND")).context["cl"].result_list
    ) == {
        vnd_food,
        vnd_coffee,
    }
    assert list(
        owner.get(_ledger_url("category", str(coffee.pk), currency="VND")).context["cl"].result_list
    ) == [vnd_coffee]
    assert set(
        owner.get(_ledger_url("category", str(food.pk), currency="USD")).context["cl"].result_list
    ) == {
        usd_food,
        usd_coffee,
    }
    assert list(
        owner.get(_ledger_url("category", str(coffee.pk), currency="USD")).context["cl"].result_list
    ) == [usd_coffee]

    # Filter choices list visible wallet currencies; transfers match the source wallet's currency.
    ledger_page = owner.get(LEDGER)
    html = ledger_page.content.decode()
    assert "VND · Đồng Việt Nam" in html
    assert "USD · Đô la Mỹ" in html
    assert "EUR · Euro" not in html
    assert set(owner.get(f"{LEDGER}?currency=VND").context["cl"].result_list) == {
        vnd_food,
        vnd_coffee,
    }
    assert set(owner.get(f"{LEDGER}?currency=USD").context["cl"].result_list) == {
        usd_food,
        usd_coffee,
        usd_to_vnd,
    }
    assert list(owner.get(f"{LEDGER}?currency=XXX").context["cl"].result_list) == []


def test_admin_empty_states_refused_month_login_and_get_only(owner: Client) -> None:
    empty = owner.get(ADMIN)
    assertContains(empty, "Chưa có ví: thêm ví ở Tài chính → Ví trước.")
    cash = make_wallet("Tiền mặt", opened_on=NOV)
    before_wallet = owner.get(ADMIN, {"month": "2026-10"})
    assertContains(before_wallet, "Tháng này chưa có giao dịch.")
    assert "Chưa có ví:" not in before_wallet.content.decode()
    no_entries = owner.get(ADMIN)
    assertContains(no_entries, "Tháng này chưa có giao dịch.")
    assertContains(no_entries, "1 500 000 VND")
    other = make_wallet("Nhận", opened_on=NOV)
    transfer(cash, other, "100", occurred_on=DEC)
    transfer_only = owner.get(ADMIN, {"month": "2027-01"})
    assertContains(transfer_only, REFUSAL)
    assertContains(transfer_only, "Báo cáo tháng 12/2026")
    assertContains(transfer_only, "100 VND")
    assert "Tháng này chưa có giao dịch." not in transfer_only.content.decode()
    assert owner.post(ADMIN).status_code == 405
    anonymous = Client().get(ADMIN)
    assert anonymous.status_code == 302
    assert str(cash.pk) not in anonymous.content.decode()
    assert "1 500 000 VND" not in anonymous.content.decode()
