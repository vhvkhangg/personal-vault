from datetime import UTC, date, datetime
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import parse_qs, urljoin, urlsplit

import pytest
from django.test import Client
from pytest_django.asserts import assertContains

from apps.finance import services
from apps.finance.models import Category, CategoryFlow, LedgerEntry, LedgerFlow
from apps.finance.tests.factories import (
    MARK,
    NOW,
    PRIVATE,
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
REPORT_JS = Path(__file__).resolve().parents[1] / "static" / "finance" / "report-form.js"
DEC, NOV = date(2026, 12, 1), date(2026, 11, 1)
WEEK_REFUSAL = "Chọn một ngày từ 01/01/1900 đến hôm nay."
MONTH_REFUSAL = "Chọn một tháng từ 01/1900 đến tháng này."
MONTHS_REFUSAL = (
    "Chọn từ tháng nào đến tháng nào, từ 01/1900 đến tháng này, "
    "tối đa 60 tháng, tháng đầu không sau tháng cuối."
)
YEAR_REFUSAL = "Chọn một năm từ 1900 đến năm nay."


class _Clock:
    def __init__(self, moment: datetime) -> None:
        self._moment = moment

    def now(self) -> datetime:
        return self._moment


class _PageParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self._current_tag: str | None = None
        self._chunks: list[str] = []
        self._current_section: str | None = None
        self._in_report_form = False
        self._in_a = False
        self._a_href: str | None = None
        self._a_chunks: list[str] = []
        self._in_script = False
        self._script_src: str | None = None
        self._script_chunks: list[str] = []
        self.h3: list[str] = []
        self.th: list[str] = []
        self.labels: list[str] = []
        self.scripts: list[tuple[str | None, str]] = []
        self.report_form_attrs: dict[str, str | None] = {}
        self.report_inputs: dict[str, dict[str, str | None]] = {}
        self.links: list[tuple[str | None, str, str]] = []  # (section h2, text, href)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr_map = dict(attrs)
        if tag == "form" and attr_map.get("action") == ADMIN:
            self._in_report_form = True
            self.report_form_attrs = attr_map
        elif tag == "input" and self._in_report_form and attr_map.get("name"):
            name = attr_map["name"]
            assert name is not None
            self.report_inputs[name] = attr_map
        elif tag == "section":
            self._current_section = None
        if tag in ("h2", "h3", "th", "label"):
            self._current_tag = tag
            self._chunks = []
        elif tag == "a" and "href" in attr_map:
            self._in_a = True
            self._a_href = attr_map["href"]
            self._a_chunks = []
        elif tag == "script":
            self._in_script = True
            self._script_src = attr_map.get("src")
            self._script_chunks = []

    def handle_data(self, data: str) -> None:
        if self._current_tag:
            self._chunks.append(data)
        if self._in_a:
            self._a_chunks.append(data)
        if self._in_script:
            self._script_chunks.append(data)

    def handle_endtag(self, tag: str) -> None:
        if tag == "form" and self._in_report_form:
            self._in_report_form = False
        elif tag == "section":
            self._current_section = None
        if tag == self._current_tag:
            text = " ".join("".join(self._chunks).split())
            if tag == "h2":
                self._current_section = text
            elif tag == "h3":
                self.h3.append(text)
            elif tag == "th":
                self.th.append(text)
            elif tag == "label":
                self.labels.append(text)
            self._current_tag = None
        if tag == "a" and self._in_a:
            text = " ".join("".join(self._a_chunks).split())
            if self._a_href is not None:
                self.links.append((self._current_section, text, self._a_href))
            self._in_a = False
        elif tag == "script" and self._in_script:
            self.scripts.append((self._script_src, "".join(self._script_chunks).strip()))
            self._in_script = False

    def link(self, text: str, *, section: str | None = None, prefix: str = "") -> str:
        matches = [
            href
            for sec, label, href in self.links
            if label == text
            and (section is None or sec == section)
            and (not prefix or href.startswith(prefix))
        ]
        assert len(matches) == 1, (
            f"expected 1 link for {text!r} (section={section!r}), got {matches}"
        )
        return matches[0]


def _parse_html(html: str) -> _PageParser:
    parser = _PageParser()
    parser.feed(html)
    return parser


def _assert_default_boxes(parsed: _PageParser, *, today: str = "2026-12-13") -> None:
    month = today[:7]
    year = today[:4]
    assert parsed.report_inputs["date"]["type"] == "date"
    assert (
        parsed.report_inputs["date"]["value"],
        parsed.report_inputs["date"]["min"],
        parsed.report_inputs["date"]["max"],
    ) == (today, "1900-01-01", today)

    assert parsed.report_inputs["month"]["type"] == "month"
    assert (
        parsed.report_inputs["month"]["value"],
        parsed.report_inputs["month"]["min"],
        parsed.report_inputs["month"]["max"],
    ) == (month, "1900-01", month)

    assert parsed.report_inputs["from"]["type"] == "month"
    assert (
        parsed.report_inputs["from"]["value"],
        parsed.report_inputs["from"]["min"],
        parsed.report_inputs["from"]["max"],
    ) == ("2026-07", "1900-01", month)

    assert parsed.report_inputs["to"]["type"] == "month"
    assert (
        parsed.report_inputs["to"]["value"],
        parsed.report_inputs["to"]["min"],
        parsed.report_inputs["to"]["max"],
    ) == (month, "1900-01", month)

    # A text box: a number box would send a mistyped year as nothing, without a word.
    assert parsed.report_inputs["year"]["type"] == "text"
    assert parsed.report_inputs["year"]["value"] == year


@pytest.fixture(autouse=True)
def freeze_finance_clock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(vault, "clock", _Clock(NOW))


@pytest.fixture
def owner() -> Client:
    return make_owner_client()  # money needs no PIN


# --- API tests ----------------------------------------------------------------------


def test_api_uses_the_report_route_and_formats_decimal_text(owner: Client) -> None:
    wallet = make_wallet("Ví USD", opened_on=NOV, currency_id=currency_id("USD"))
    expense = make_category("Phí")
    book(wallet, expense, "12.34", occurred_on=DEC)
    response = owner.get(API, {"month": "2026-12"})
    assert response.status_code == 200
    assert response.resolver_match.url_name == "get_ledger_report"
    data = response.json()
    assert data["kind"] == "month"
    assert data["first"] == "2026-12-01"
    assert data["last"] == "2026-12-31"
    assert "month" not in data
    (block,) = data["currencies"]
    assert set(block) == {
        "currency",
        "totals",
        "expense",
        "income",
        "wallets",
        "wallet_total",
        "rows",
    }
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
    assert block["rows"][0] == block["totals"] | {
        "first": "2026-12-01",
        "last": "2026-12-31",
    }
    assert block["rows"][-1] == {
        "first": "2026-01-01",
        "last": "2026-01-31",
        "income": "0.00",
        "expense": "0.00",
        "net": "0.00",
    }
    assert owner.get(API).json() == data


def test_api_supports_every_kind_defaults_422_and_400_refusals(owner: Client) -> None:
    wallet = make_wallet("Ví thử", opened_on=date(2025, 1, 1))
    cat = make_category("Ăn uống")
    book(wallet, cat, "100", occurred_on=date(2026, 7, 10))
    book(wallet, cat, "200", occurred_on=date(2026, 12, 10))

    # Defaults for each kind + ignoring parameters of other kinds
    week_default = owner.get(API, {"kind": "week", "month": "bad", "year": "bad"})
    assert week_default.status_code == 200
    week_data = week_default.json()
    assert (week_data["kind"], week_data["first"], week_data["last"]) == (
        "week",
        "2026-12-07",
        "2026-12-13",
    )
    assert len(week_data["currencies"][0]["rows"]) == 12
    assert week_data["currencies"][0]["totals"]["expense"] == "200"

    months_default = owner.get(API, {"kind": "months", "date": "bad"})
    assert months_default.status_code == 200
    months_data = months_default.json()
    assert (months_data["kind"], months_data["first"], months_data["last"]) == (
        "months",
        "2026-07-01",
        "2026-12-31",
    )
    assert months_data["currencies"][0]["totals"]["expense"] == "300"
    assert len(months_data["currencies"][0]["rows"]) == 6

    year_default = owner.get(API, {"kind": "year", "from": "bad"})
    assert year_default.status_code == 200
    year_data = year_default.json()
    assert (year_data["kind"], year_data["first"], year_data["last"]) == (
        "year",
        "2026-01-01",
        "2026-12-31",
    )
    assert year_data["currencies"][0]["totals"]["expense"] == "300"
    assert len(year_data["currencies"][0]["rows"]) == 12

    # Explicit parameters
    explicit_months = owner.get(API, {"kind": "months", "from": "2026-07", "to": "2026-07"})
    assert explicit_months.status_code == 200
    assert explicit_months.json()["currencies"][0]["totals"]["expense"] == "100"

    explicit_year = owner.get(API, {"kind": "year", "year": "2025"})
    assert explicit_year.status_code == 200
    assert explicit_year.json()["currencies"][0]["totals"]["expense"] == "0"

    # Unknown kind -> 422
    assert owner.get(API, {"kind": "quarter"}).status_code == 422

    # Refused params -> 400 with exact text
    for params, expected_text in (
        ({"kind": "week", "date": "2026-12-14"}, WEEK_REFUSAL),
        ({"kind": "week", "date": "not-a-date"}, WEEK_REFUSAL),
        ({"kind": "month", "month": "2026-13"}, MONTH_REFUSAL),
        ({"kind": "months", "from": "2026-07"}, MONTHS_REFUSAL),
        ({"kind": "months", "from": "2026-12", "to": "2026-07"}, MONTHS_REFUSAL),
        ({"kind": "year", "year": "1899"}, YEAR_REFUSAL),
        ({"kind": "year", "year": "abc"}, YEAR_REFUSAL),
    ):
        refused = owner.get(API, params)
        assert refused.status_code == 400
        assert refused.json() == {"detail": expected_text}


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
        assert invalid.json() == {"detail": MONTH_REFUSAL}
        (prior,) = client.get(API, {"month": "2026-11"}).json()["currencies"]
        assert prior["expense"][0]["name"] == category.name
        assert prior["expense"][0]["amount"] == "200"
        assert prior["wallets"][0]["name"] == f"Ví thử {MARK}"
        unlock(client)


# --- Admin page tests ---------------------------------------------------------------


def test_report_form_script_restores_active_fields_on_pageshow() -> None:
    source = REPORT_JS.read_text(encoding="utf-8")
    assert "addEventListener('change', showFields)" in source
    assert "window.addEventListener('pageshow', showFields)" in source


def test_admin_report_monthly_walkthrough_exact_headers_and_ledger_links(owner: Client) -> None:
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
    fx_in = transfer(usd, cash, "10.00", to_amount="250000", occurred_on=DEC)
    expense = make_category("Phí USD")
    book(usd, expense, "12.34", occurred_on=DEC)

    for path in (LEDGER, WALLETS):
        page = owner.get(path)
        assertContains(page, f'<a href="{ADMIN}">Báo cáo</a>', html=True)
        assert "Báo cáo tháng" not in page.content.decode()

    response = owner.get(ADMIN)
    html = response.content.decode()
    parsed = _parse_html(html)
    assertContains(response, "Báo cáo tháng 12/2026")
    assert '<li aria-current="page">Báo cáo</li>' in html
    assert (
        parsed.h3
        == [
            "Tổng quan",
            "Chi theo danh mục",
            "Thu theo danh mục",
            "Ví",
            "12 tháng gần đây",
        ]
        * 2
    )
    assert set(parsed.labels) == {"Kiểu", "Ngày", "Tháng", "Từ tháng", "Đến tháng", "Năm"}
    for col in (
        "Thu",
        "Chi",
        "Chênh lệch",
        "Danh mục",
        "Số tiền",
        "Tỷ lệ",
        "Chung",
        "Ví",
        "Đầu kỳ",
        "Chuyển vào",
        "Chuyển ra",
        "Cuối kỳ",
        "Tổng",
        "Tháng",
    ):
        assert col in parsed.th
    assert "Đầu tháng" not in parsed.th
    assert "Cuối tháng" not in parsed.th
    # Restored monthly walkthrough amounts, shares, button text, and USD category name.
    for text in (
        "Xem",
        "20 000 000 VND",
        "4 500 000 VND",
        "15 500 000 VND",
        "1 200 000 VND",
        "27%",
        "300 000 VND",
        "900 000 VND",
        "3 000 000 VND",
        "67%",
        "12.34 USD",
        expense.name,
    ):
        assertContains(response, text)

    # All five boxes present without JS (none hidden or disabled), with exact default
    # value/min/max and novalidate on the form so out-of-range inactive boxes never block submit.
    assert "novalidate" in parsed.report_form_attrs
    _assert_default_boxes(parsed)
    form_start = html.index("<form", html.index('id="content"') if 'id="content"' in html else 0)
    form_html = html[form_start : html.index("</form>", form_start)]
    assert "hidden" not in form_html
    assert "disabled" not in form_html
    assert any(src and "finance/report-form.js" in src for src, _ in parsed.scripts)
    report_inline = [body for src, body in parsed.scripts if src is None and "report" in body]
    assert report_inline == []

    # Without JS, submitting all boxes together ignores boxes belonging to other kinds.
    no_js = owner.get(
        ADMIN,
        {
            "kind": "month",
            "date": "not-a-date",
            "month": "2026-11",
            "from": "not-a-month",
            "to": "not-a-month",
            "year": "1899",
        },
    )
    assertContains(no_js, "Báo cáo tháng 11/2026")
    assert "errornote" not in no_js.content.decode()

    # Navigation: current month has Kỳ trước, no Kỳ sau
    assertContains(response, '<a href="?kind=month&amp;month=2026-11">Kỳ trước</a>', html=True)
    assert "Kỳ sau" not in html

    assert html.index("<h2>VND</h2>") < html.index("<h2>USD</h2>")
    # Extract the real links out of the page itself and open each one.
    cash_link = parsed.link(f"Tiền mặt {MARK}", section="VND", prefix=LEDGER)
    food_link = parsed.link(food.name, section="VND", prefix=LEDGER)
    coffee_link = parsed.link(coffee.name, section="VND", prefix=LEDGER)
    assert parse_qs(urlsplit(cash_link).query) == {
        "wallet": [str(cash.pk)],
        "period": ["2026-12-01..2026-12-31"],
    }
    assert parse_qs(urlsplit(food_link).query) == {
        "category": [str(food.pk)],
        "currency": ["VND"],
        "period": ["2026-12-01..2026-12-31"],
    }
    assert parse_qs(urlsplit(coffee_link).query) == {
        "category": [str(coffee.pk)],
        "currency": ["VND"],
        "period": ["2026-12-01..2026-12-31"],
    }
    assert '">Chung</a>' not in html
    assert "occurred_on__year" not in html
    assert "occurred_on__month" not in html

    (vnd, _) = response.context["report"].currencies
    cash_row = next(line for line in vnd.wallets if line.wallet_id == cash.pk)
    assert (cash_row.start, cash_row.expense, cash_row.transfer_in, cash_row.end) == (
        1500000,
        1200000,
        2250000,
        2550000,
    )
    assertContains(owner.get(WALLETS), "2 550 000 VND")
    assertContains(response, "2 550 000 VND")

    food_list = owner.get(food_link)
    assert food_list.status_code == 200
    assert {row.pk for row in food_list.context["cl"].result_list} == {top_entry.pk, selected.pk}
    coffee_list = owner.get(coffee_link)
    assert coffee_list.status_code == 200
    assert list(coffee_list.context["cl"].result_list) == [selected]
    cash_list = owner.get(cash_link)
    assert cash_list.status_code == 200
    assert {row.pk for row in cash_list.context["cl"].result_list} == {
        selected.pk,
        moved.pk,
        fx_in.pk,
        top_entry.pk,
    }

    nov_row_link = parsed.link("11/2026", section="VND", prefix="?")
    assert nov_row_link == "?kind=month&month=2026-11"
    last_month = owner.get(urljoin(ADMIN, nov_row_link))
    last_month_parsed = _parse_html(last_month.content.decode())
    assertContains(last_month, "Báo cáo tháng 11/2026")
    assert last_month_parsed.report_inputs["month"]["value"] == "2026-11"
    assertContains(last_month, '<a href="?kind=month&amp;month=2026-10">Kỳ trước</a>', html=True)
    assertContains(last_month, '<a href="?kind=month&amp;month=2026-12">Kỳ sau</a>', html=True)
    assertContains(last_month, "100 VND")


def test_walkthrough_1_year_and_walkthrough_2_week_and_months_report(
    owner: Client, monkeypatch: pytest.MonkeyPatch
) -> None:
    dec25 = datetime(2026, 12, 25, 10, tzinfo=UTC)
    monkeypatch.setattr(vault, "clock", _Clock(dec25))

    cash = make_wallet("Tiền mặt", now=dec25, opened_on=date(2025, 1, 1), opening_balance="1000000")
    food = make_category("Ăn uống")
    coffee = make_category("Cà phê", parent_id=food.pk)
    salary = make_category("Lương", flow=CategoryFlow.INCOME)

    def add(cat: Category, amount: str, day: date) -> LedgerEntry:
        return services.create_ledger_entry(
            mode=PRIVATE,
            now=dec25,
            flow=LedgerFlow(cat.flow),
            wallet_id=cash.pk,
            category_id=cat.pk,
            amount=amount,
            occurred_on=day,
            note=MARK,
        )

    add(food, "150000", date(2025, 12, 20))  # previous year, excluded from 2026
    jan_entry = add(salary, "10000000", date(2026, 1, 15))
    prev_week_entry = add(food, "200000", date(2026, 12, 16))
    trip_food = add(food, "350000", date(2026, 12, 25))
    trip_coffee = add(coffee, "150000", date(2026, 12, 25))

    # Walk-through 1: Year 2026
    year_page = owner.get(ADMIN, {"kind": "year", "year": "2026"})
    year_html = year_page.content.decode()
    year_parsed = _parse_html(year_html)
    assertContains(year_page, "Báo cáo năm 2026")
    assert year_parsed.report_inputs["year"]["value"] == "2026"
    assert "Báo cáo tháng" not in year_html
    assert year_parsed.h3 == [
        "Tổng quan",
        "Chi theo danh mục",
        "Thu theo danh mục",
        "Ví",
        "Từng tháng",
    ]
    assert "Tháng" in year_parsed.th
    assert "Tuần" not in year_parsed.th
    assertContains(year_page, "10 000 000 VND")
    assertContains(year_page, "700 000 VND")
    assertContains(year_page, "9 300 000 VND")
    assertContains(year_page, '<a href="?kind=year&amp;year=2025">Kỳ trước</a>', html=True)
    assert "Kỳ sau" not in year_html
    for month in range(1, 13):
        assertContains(
            year_page, f'<a href="?kind=month&amp;month=2026-{month:02d}">{month:02d}/2026</a>',
            html=True,
        )  # fmt: skip
    year_wallet_href = year_parsed.link(f"Tiền mặt {MARK}", section="VND", prefix=LEDGER)
    year_food_href = year_parsed.link(food.name, section="VND", prefix=LEDGER)
    year_coffee_href = year_parsed.link(coffee.name, section="VND", prefix=LEDGER)
    assert {row.pk for row in owner.get(year_wallet_href).context["cl"].result_list} == {
        jan_entry.pk,
        prev_week_entry.pk,
        trip_food.pk,
        trip_coffee.pk,
    }
    assert {row.pk for row in owner.get(year_food_href).context["cl"].result_list} == {
        prev_week_entry.pk,
        trip_food.pk,
        trip_coffee.pk,
    }
    assert list(owner.get(year_coffee_href).context["cl"].result_list) == [trip_coffee]

    prev_year_page = owner.get(urljoin(ADMIN, year_parsed.link("Kỳ trước")))
    assert _parse_html(prev_year_page.content.decode()).report_inputs["year"]["value"] == "2025"

    # Walk-through 2: Week of 25/12/2026 -> 21/12/2026 to 27/12/2026, prev -> 14/12 to 20/12
    week_page = owner.get(ADMIN, {"kind": "week", "date": "2026-12-25"})
    week_html = week_page.content.decode()
    week_parsed = _parse_html(week_html)
    assertContains(week_page, "Báo cáo tuần 21/12/2026 \u2013 27/12/2026")
    assert week_parsed.report_inputs["date"]["value"] == "2026-12-25"
    assert "Báo cáo tháng" not in week_html
    assert week_parsed.h3 == [
        "Tổng quan",
        "Chi theo danh mục",
        "Thu theo danh mục",
        "Ví",
        "12 tuần gần đây",
    ]
    assert "Tuần" in week_parsed.th
    assert "Tháng" not in week_parsed.th
    assertContains(week_page, "500 000 VND")
    assertContains(week_page, '<a href="?kind=week&amp;date=2026-12-14">Kỳ trước</a>', html=True)
    assert "Kỳ sau" not in week_html
    assertContains(
        week_page,
        '<a href="?kind=week&amp;date=2026-12-21">21/12/2026 \u2013 27/12/2026</a>',
        html=True,
    )
    assertContains(
        week_page,
        '<a href="?kind=week&amp;date=2026-12-14">14/12/2026 \u2013 20/12/2026</a>',
        html=True,
    )
    week_wallet_href = week_parsed.link(f"Tiền mặt {MARK}", section="VND", prefix=LEDGER)
    week_food_href = week_parsed.link(food.name, section="VND", prefix=LEDGER)
    week_coffee_href = week_parsed.link(coffee.name, section="VND", prefix=LEDGER)
    assert {row.pk for row in owner.get(week_wallet_href).context["cl"].result_list} == {
        trip_food.pk,
        trip_coffee.pk,
    }
    assert {row.pk for row in owner.get(week_food_href).context["cl"].result_list} == {
        trip_food.pk,
        trip_coffee.pk,
    }
    assert list(owner.get(week_coffee_href).context["cl"].result_list) == [trip_coffee]

    prev_week_page = owner.get(urljoin(ADMIN, week_parsed.link("Kỳ trước")))
    assertContains(prev_week_page, "Báo cáo tuần 14/12/2026 \u2013 20/12/2026")
    assert _parse_html(prev_week_page.content.decode()).report_inputs["date"]["value"] == (
        "2026-12-14"
    )
    assertContains(prev_week_page, "200 000 VND")
    assertContains(prev_week_page, '<a href="?kind=week&amp;date=2026-12-21">Kỳ sau</a>', html=True)

    # Several months: 07/2026 to 12/2026
    months_page = owner.get(ADMIN, {"kind": "months", "from": "2026-07", "to": "2026-12"})
    months_html = months_page.content.decode()
    months_parsed = _parse_html(months_html)
    assertContains(months_page, "Báo cáo từ 07/2026 đến 12/2026")
    assert (
        months_parsed.report_inputs["from"]["value"],
        months_parsed.report_inputs["to"]["value"],
    ) == ("2026-07", "2026-12")
    assert "Báo cáo tháng" not in months_html
    assert months_parsed.h3 == [
        "Tổng quan",
        "Chi theo danh mục",
        "Thu theo danh mục",
        "Ví",
        "Từng tháng",
    ]
    assertContains(
        months_page,
        '<a href="?kind=months&amp;from=2026-01&amp;to=2026-06">Kỳ trước</a>',
        html=True,
    )
    assert "Kỳ sau" not in months_html
    months_wallet_href = months_parsed.link(f"Tiền mặt {MARK}", section="VND", prefix=LEDGER)
    months_food_href = months_parsed.link(food.name, section="VND", prefix=LEDGER)
    months_coffee_href = months_parsed.link(coffee.name, section="VND", prefix=LEDGER)
    assert {row.pk for row in owner.get(months_wallet_href).context["cl"].result_list} == {
        prev_week_entry.pk,
        trip_food.pk,
        trip_coffee.pk,
    }
    assert {row.pk for row in owner.get(months_food_href).context["cl"].result_list} == {
        prev_week_entry.pk,
        trip_food.pk,
        trip_coffee.pk,
    }
    assert list(owner.get(months_coffee_href).context["cl"].result_list) == [trip_coffee]

    first_half = owner.get(urljoin(ADMIN, months_parsed.link("Kỳ trước")))
    first_half_parsed = _parse_html(first_half.content.decode())
    assertContains(first_half, "Báo cáo từ 01/2026 đến 06/2026")
    assert (
        first_half_parsed.report_inputs["from"]["value"],
        first_half_parsed.report_inputs["to"]["value"],
    ) == ("2026-01", "2026-06")
    assertContains(
        first_half,
        '<a href="?kind=months&amp;from=2025-07&amp;to=2025-12">Kỳ trước</a>',
        html=True,
    )
    assertContains(
        first_half,
        '<a href="?kind=months&amp;from=2026-07&amp;to=2026-12">Kỳ sau</a>',
        html=True,
    )


def test_pre_1900_rows_are_plain_text_and_lower_limit_hides_previous(owner: Client) -> None:
    make_wallet("Ví cổ", opened_on=date(1900, 1, 1))

    week_1900 = owner.get(ADMIN, {"kind": "week", "date": "1900-01-01"})
    week_html = week_1900.content.decode()
    assert "Kỳ trước" not in week_html
    assertContains(week_1900, '<a href="?kind=week&amp;date=1900-01-08">Kỳ sau</a>', html=True)
    assertContains(
        week_1900,
        '<a href="?kind=week&amp;date=1900-01-01">01/01/1900 \u2013 07/01/1900</a>',
        html=True,
    )
    assert "25/12/1899 \u2013 31/12/1899" in week_html
    assert "?kind=week&amp;date=1899-12-25" not in week_html

    month_1900 = owner.get(ADMIN, {"kind": "month", "month": "1900-01"})
    month_html = month_1900.content.decode()
    assert "Kỳ trước" not in month_html
    assertContains(month_1900, '<a href="?kind=month&amp;month=1900-02">Kỳ sau</a>', html=True)
    assertContains(month_1900, '<a href="?kind=month&amp;month=1900-01">01/1900</a>', html=True)
    assert "12/1899" in month_html
    assert "?kind=month&amp;month=1899-12" not in month_html


def test_closed_at_zero_currency_omits_wallet_table_but_keeps_block_and_rows(
    owner: Client,
) -> None:
    usd = make_wallet(
        "USD đóng", opened_on=NOV, opening_balance="10.00", currency_id=currency_id("USD")
    )
    book(usd, make_category("Phí"), "10.00", occurred_on=date(2026, 11, 20))
    services.update_wallet(usd.pk, mode=PRIVATE, now=NOW, changes={"closed": True})

    response = owner.get(ADMIN)
    parsed = _parse_html(response.content.decode())
    assertContains(response, "<h2>USD</h2>", html=True)
    assertContains(response, "Kỳ này chưa có giao dịch.")
    assertContains(response, "10.00 USD")
    assert "Ví" not in parsed.h3
    assert parsed.h3 == ["Tổng quan", "Chi theo danh mục", "Thu theo danh mục", "12 tháng gần đây"]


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
    vnd_prev = book(vnd, coffee, "20000", occurred_on=NOV)
    usd_prev = book(usd, food, "5.00", occurred_on=NOV)
    usd_to_vnd = transfer(usd, vnd, "50.00", to_amount="1250000", occurred_on=DEC)

    report_parsed = _parse_html(owner.get(ADMIN).content.decode())
    vnd_food_link = report_parsed.link(food.name, section="VND", prefix=LEDGER)
    vnd_coffee_link = report_parsed.link(coffee.name, section="VND", prefix=LEDGER)
    usd_food_link = report_parsed.link(food.name, section="USD", prefix=LEDGER)
    usd_coffee_link = report_parsed.link(coffee.name, section="USD", prefix=LEDGER)

    assert set(owner.get(vnd_food_link).context["cl"].result_list) == {vnd_food, vnd_coffee}
    assert list(owner.get(vnd_coffee_link).context["cl"].result_list) == [vnd_coffee]
    assert set(owner.get(usd_food_link).context["cl"].result_list) == {usd_food, usd_coffee}
    assert list(owner.get(usd_coffee_link).context["cl"].result_list) == [usd_coffee]

    ledger_page = owner.get(LEDGER)
    html = ledger_page.content.decode()
    assert "VND · Đồng Việt Nam" in html
    assert "USD · Đô la Mỹ" in html
    assert "EUR · Euro" not in html
    assert set(owner.get(f"{LEDGER}?currency=VND").context["cl"].result_list) == {
        vnd_food,
        vnd_coffee,
        vnd_prev,
    }
    assert set(owner.get(f"{LEDGER}?currency=USD").context["cl"].result_list) == {
        usd_food,
        usd_coffee,
        usd_prev,
        usd_to_vnd,
    }
    assert list(owner.get(f"{LEDGER}?currency=XXX").context["cl"].result_list) == []


def test_admin_empty_states_all_refusals_login_and_get_only(owner: Client) -> None:
    empty = owner.get(ADMIN)
    assertContains(empty, "Chưa có ví: thêm ví ở Tài chính → Ví trước.")
    cash = make_wallet("Tiền mặt", opened_on=NOV)
    before_wallet = owner.get(ADMIN, {"month": "2026-10"})
    assertContains(before_wallet, "Kỳ này chưa có giao dịch.")
    assert "Chưa có ví:" not in before_wallet.content.decode()
    no_entries = owner.get(ADMIN)
    assertContains(no_entries, "Kỳ này chưa có giao dịch.")
    assertContains(no_entries, "1 500 000 VND")

    other = make_wallet("Nhận", opened_on=NOV)
    transfer(cash, other, "100", occurred_on=DEC)
    for params, expected_msg in (
        ({"kind": "week", "date": "2027-01-01"}, WEEK_REFUSAL),
        ({"kind": "month", "month": "2027-01"}, MONTH_REFUSAL),
        ({"kind": "months", "from": "2026-07"}, MONTHS_REFUSAL),
        ({"kind": "bogus"}, MONTH_REFUSAL),
    ):
        refused = owner.get(ADMIN, params)
        refused_parsed = _parse_html(refused.content.decode())
        assertContains(refused, expected_msg)
        assertContains(refused, "Báo cáo tháng 12/2026")
        assertContains(refused, '<option value="month" selected>Tháng</option>', html=True)
        _assert_default_boxes(refused_parsed)
        assertContains(refused, "100 VND")
        assert "Kỳ này chưa có giao dịch." not in refused.content.decode()

    # A refused year stays on the page to be mended: its kind chosen, its text in the box.
    refused = owner.get(ADMIN, {"kind": "year", "year": "2027"})
    assertContains(refused, YEAR_REFUSAL)
    assertContains(refused, "Báo cáo tháng 12/2026")
    assertContains(refused, '<option value="year" selected>Năm</option>', html=True)
    assert _parse_html(refused.content.decode()).report_inputs["year"]["value"] == "2027"

    assert owner.post(ADMIN).status_code == 405
    anonymous = Client().get(ADMIN)
    assert anonymous.status_code == 302
    assert str(cash.pk) not in anonymous.content.decode()
    assert "1 500 000 VND" not in anonymous.content.decode()


# --- LedgerPeriodFilter tests -------------------------------------------------------


def test_ledger_period_filter_absent_combined_bad_reversed_and_change_return(
    owner: Client,
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=NOV)
    food = make_category("Ăn uống")
    salary = make_category("Lương", flow=CategoryFlow.INCOME)
    earlier = book(cash, food, "100", occurred_on=date(2026, 12, 6))
    inside_start = book(cash, food, "200", occurred_on=date(2026, 12, 7))
    inside_income = book(cash, salary, "500", occurred_on=date(2026, 12, 10))
    inside_end = book(cash, food, "300", occurred_on=date(2026, 12, 13))

    # Absent when not used
    plain = owner.get(LEDGER)
    assert plain.status_code == 200
    assert "khoảng ngày" not in plain.content.decode().lower()
    assert {row.pk for row in plain.context["cl"].result_list} == {
        earlier.pk,
        inside_start.pk,
        inside_income.pk,
        inside_end.pk,
    }

    # Active with label and kept together with other filters by following the real sidebar link.
    filtered = owner.get(LEDGER, {"wallet": str(cash.pk), "period": "2026-12-07..2026-12-13"})
    assert filtered.status_code == 200
    filtered_html = filtered.content.decode()
    filtered_parsed = _parse_html(filtered_html)
    assert "khoảng ngày" in filtered_html.lower()
    assert "07/12/2026 \u2013 13/12/2026" in filtered_html
    assert {row.pk for row in filtered.context["cl"].result_list} == {
        inside_start.pk,
        inside_income.pk,
        inside_end.pk,
    }
    expense_filter_href = filtered_parsed.link("Chi", prefix="?")
    assert parse_qs(urlsplit(expense_filter_href).query) == {
        "flow__exact": ["expense"],
        "wallet": [str(cash.pk)],
        "period": ["2026-12-07..2026-12-13"],
    }
    combined = owner.get(urljoin(LEDGER, expense_filter_href))
    assert combined.status_code == 200
    assert {row.pk for row in combined.context["cl"].result_list} == {
        inside_start.pk,
        inside_end.pk,
    }

    # Bad value and reversed range show empty list and "không đọc được"
    for bad in ("not-a-range", "2026-12-13..2026-12-07", "", "2026-02-29..2026-03-01"):
        res = owner.get(LEDGER, {"period": bad})
        assert res.status_code == 200
        assert list(res.context["cl"].result_list) == []
        assertContains(res, "0 giao dịch")
        assertContains(res, "không đọc được")

    # Follow the real change-page link rendered in the period-filtered list and save.
    period_only = owner.get(LEDGER, {"period": "2026-12-07..2026-12-13"})
    period_parsed = _parse_html(period_only.content.decode())
    change_hrefs = [
        href
        for _, _, href in period_parsed.links
        if href.startswith(f"{LEDGER}{inside_start.pk}/change/")
    ]
    assert len(change_hrefs) == 1
    change_url = change_hrefs[0]
    change_get = owner.get(change_url)
    assert change_get.status_code == 200
    form = change_get.context["adminform"].form
    post_data = {
        "flow": LedgerFlow.EXPENSE,
        "wallet": str(cash.pk),
        "amount": "200",
        "category": str(food.pk),
        "to_wallet": "",
        "to_amount": "",
        "occurred_on": "2026-12-07",
        "note": "đã sửa",
        "pv_state": form["pv_state"].value(),
        "_save": "Lưu",
    }
    saved = owner.post(change_url, post_data)
    assert saved.status_code == 302
    assert saved["Location"] == f"{LEDGER}?period=2026-12-07..2026-12-13"
