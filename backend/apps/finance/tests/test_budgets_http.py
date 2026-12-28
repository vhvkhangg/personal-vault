"""HTTP tests for the budgets admin page, report columns, ledger notices, home box and API."""

from __future__ import annotations

import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime
from typing import Any

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django.asserts import assertContains

from apps.finance import services
from apps.finance.models import Budget, Category, CategoryFlow, LedgerEntry, LedgerFlow
from apps.finance.tests.factories import (
    NOW,
    PRIVATE,
    PUBLIC,
    book,
    currency_id,
    make_category,
    make_wallet,
)
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock


class _FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def now(self) -> datetime:
        return self.current


pytestmark = pytest.mark.django_db

START = date(2026, 1, 1)
DEC = date(2026, 12, 1)
JAN = date(2027, 1, 1)
FEB = date(2027, 2, 1)
MAR = date(2027, 3, 1)
NOV = date(2026, 11, 1)

ADMIN_BUDGETS = "/admin/finance/ledgerentry/budgets/"
ADMIN_LEDGER = "/admin/finance/ledgerentry/"
ADMIN_REPORT = "/admin/finance/ledgerentry/report/"
API_BUDGETS = "/api/budgets"


@pytest.fixture(autouse=True)
def frozen_clock() -> Iterator[_FakeClock]:
    clock = _FakeClock(NOW)
    previous = vault.clock
    vault.clock = clock
    try:
        yield clock
    finally:
        vault.clock = previous


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def _post_form_html(html: str) -> str:
    match = re.search(
        rf'<form[^>]+method="post"[^>]+action="{re.escape(ADMIN_BUDGETS)}"[^>]*>(.*?)</form>',
        html,
        re.DOTALL | re.IGNORECASE,
    )
    assert match is not None, "missing budgets POST form"
    return match.group(1)


def _extract_hidden(html: str, name: str) -> str:
    match = re.search(
        rf'<input[^>]+type="hidden"[^>]+name="{re.escape(name)}"[^>]+value="([^"]*)"', html
    )
    assert match is not None, f"missing hidden input {name}"
    return match.group(1)


def _extract_input_value(html: str, name: str) -> str:
    match = re.search(rf'<input[^>]+name="{re.escape(name)}"[^>]+value="([^"]*)"', html)
    assert match is not None, f"missing input {name}"
    return match.group(1)


def _form_payload(
    html: str, *, overrides: dict[str, str] | None = None, scope: str = "from_here"
) -> dict[str, str]:
    post_html = _post_form_html(html)
    payload: dict[str, str] = {
        "month": _extract_hidden(post_html, "month"),
        "currency": _extract_hidden(post_html, "currency"),
        "pv_state": _extract_hidden(post_html, "pv_state"),
        "scope": scope,
    }
    for match in re.finditer(r'<input[^>]+name="(amount_[^"]+)"[^>]+value="([^"]*)"', post_html):
        payload[match.group(1)] = match.group(2)
    if overrides:
        payload.update(overrides)
    return payload


# --- Admin page walk-throughs 3, 4 and 5, texts, tree order, escaping ----------------------


def test_walkthrough_3_4_and_5_and_every_spec_text(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    coffee = services.create_category(name="Cà phê", flow=CategoryFlow.EXPENSE, parent_id=food.pk)
    gift = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Quà tặng")
    book(cash, food, "700000", occurred_on=date(2026, 12, 2))
    book(cash, coffee, "500000", occurred_on=date(2026, 12, 3))

    # Ledger changelist shows button "Ngân sách".
    changelist = owner.get(ADMIN_LEDGER)
    assertContains(changelist, f'<a href="{ADMIN_BUDGETS}">Ngân sách</a>', html=True)

    # Walk-through 3: December 2026 budgets.
    xoi = services.create_category(name="Xôi", flow=CategoryFlow.EXPENSE, parent_id=food.pk)
    page = owner.get(ADMIN_BUDGETS)
    assert page.status_code == 200
    html = page.content.decode()
    assert "Ngân sách tháng 12/2026" in html
    assert (
        "Đặt một lần, các tháng sau tự dùng lại. Ví dụ: 3000000. Để trống: không đặt ngân sách."
        in html
    )
    assert '<label for="budget-currency">Tiền tệ</label>' not in html
    # Tree order: child "Xôi" under "Ăn uống" stands before top category "Đi lại".
    assert (
        html.index("Ăn uống") < html.index("Cà phê") < html.index(xoi.name) < html.index("Đi lại")
    )

    payload = _form_payload(
        html, overrides={f"amount_{food.pk}": "3000000", f"amount_{coffee.pk}": "500000"}
    )
    saved = owner.post(ADMIN_BUDGETS, payload, follow=True)
    assert saved.status_code == 200
    saved_html = saved.content.decode()
    assert "Đã lưu ngân sách tháng 12/2026." in saved_html
    assert "1 200 000" in saved_html
    assert "Còn 1 800 000" in saved_html
    assert "Vừa hết" in saved_html

    # January has the same budget without typing it again.
    jan = owner.get(f"{ADMIN_BUDGETS}?month=2027-01")
    assert jan.status_code == 200
    jan_html = jan.content.decode()
    assert "Ngân sách tháng 01/2027" in jan_html
    assert _extract_input_value(jan_html, f"amount_{food.pk}") == "3000000"
    assert _extract_input_value(jan_html, f"amount_{coffee.pk}") == "500000"

    # Walk-through 4: Tết — February 2027 Quà tặng 5 000 000 "Chỉ tháng này".
    _ = services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=currency_id("VND"),
        amounts={gift.pk: "1000000"},
        only_this_month=False,
    )
    feb = owner.get(f"{ADMIN_BUDGETS}?month=2027-02")
    feb_html = feb.content.decode()
    feb_post = owner.post(
        ADMIN_BUDGETS,
        _form_payload(
            feb_html, overrides={f"amount_{gift.pk}": "5000000"}, scope="only_this_month"
        ),
        follow=True,
    )
    assert feb_post.status_code == 200
    assert "month=2027-02" in feb_post.redirect_chain[-1][0]
    feb_after = feb_post.content.decode()
    assert "Đã lưu ngân sách tháng 02/2027." in feb_after
    assert "chỉ tháng này" in feb_after
    assert _extract_input_value(feb_after, f"amount_{gift.pk}") == "5000000"

    # March is back to 1 000 000.
    mar = owner.get(f"{ADMIN_BUDGETS}?month=2027-03").content.decode()
    assert _extract_input_value(mar, f"amount_{gift.pk}") == "1000000"
    assert "chỉ tháng này" not in mar

    # Changing Quà tặng in Jan "từ tháng này trở đi" reports keeping Feb.
    jan2 = owner.get(f"{ADMIN_BUDGETS}?month=2027-01").content.decode()
    jan_saved = owner.post(
        ADMIN_BUDGETS,
        _form_payload(jan2, overrides={f"amount_{gift.pk}": "1500000"}, scope="from_here"),
        follow=True,
    )
    assert (
        "Tháng 02/2027 đã có ngân sách riêng cho Quà tặng nên giữ nguyên."
        in jan_saved.content.decode()
    )

    # Submitting with nothing changed shows the unchanged message.
    jan3 = owner.get(f"{ADMIN_BUDGETS}?month=2027-01").content.decode()
    no_change = owner.post(ADMIN_BUDGETS, _form_payload(jan3), follow=True)
    assert "Ngân sách không có gì thay đổi." in no_change.content.decode()

    # Walk-through 5: enter a dinner of 1 950 000 (total 3 150 000 on 3 000 000) in ledger admin.
    add_resp = owner.post(
        "/admin/finance/ledgerentry/add/",
        {
            "pv_mode": "PUBLIC",
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "1950000",
            "category": str(food.pk),
            "occurred_on": "2026-12-10",
            "note": "Ăn tối",
        },
        follow=True,
    )
    assert add_resp.status_code == 200
    add_html = add_resp.content.decode()
    assert "Ăn uống tháng 12/2026: đã chi 3 150 000 trên 3 000 000 VND, vượt 150 000." in add_html

    # Admin home page says "Vượt ngân sách tháng này: Ăn uống." with no amount.
    home = owner.get("/admin/")
    home_html = home.content.decode()
    assert "Tài chính" in home_html
    assert "Vượt ngân sách tháng này: Ăn uống." in home_html
    assert "3 150 000" not in home_html
    assert "3 000 000" not in home_html
    assert "150 000" not in home_html


def test_budgets_page_currency_picker_closed_wallet_no_category_past_and_escaping(
    owner: Client,
) -> None:
    vnd = currency_id("VND")
    usd = currency_id("USD")

    # Closed USD wallet without a budget does NOT show "Tiền tệ".
    usd_wallet = make_wallet("Ví USD", currency_id=usd, opened_on=START)
    services.update_wallet(usd_wallet.pk, mode=PRIVATE, now=NOW, changes={"closed": True})
    assert (
        '<label for="budget-currency">Tiền tệ</label>'
        not in owner.get(ADMIN_BUDGETS).content.decode()
    )

    # Open USD wallet shows "Tiền tệ"; add USD budget and close wallet -> still shown & reachable.
    services.update_wallet(usd_wallet.pk, mode=PRIVATE, now=NOW, changes={"closed": False})
    assert (
        '<label for="budget-currency">Tiền tệ</label>' in owner.get(ADMIN_BUDGETS).content.decode()
    )
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=usd,
        amounts={food.pk: "100.00"},
        only_this_month=False,
    )
    services.update_wallet(usd_wallet.pk, mode=PRIVATE, now=NOW, changes={"closed": True})
    html = owner.get(ADMIN_BUDGETS).content.decode()
    assert '<label for="budget-currency">Tiền tệ</label>' in html
    usd_page = owner.get(f"{ADMIN_BUDGETS}?currency={usd}").content.decode()
    assert _extract_input_value(usd_page, f"amount_{food.pk}") == "100.00"

    # Past month shows text in place of boxes and no "Lưu".
    past = owner.get(f"{ADMIN_BUDGETS}?month=2026-11").content.decode()
    assert "Ngân sách tháng 11/2026" in past
    assert f'name="amount_{food.pk}"' not in past
    assert ">Lưu<" not in past

    # Bad / out-of-range GET month falls back to this month with Month text; bad currency -> VND.
    for query in ("?month=bad", "?month=1899-12", "?month=2028-01"):
        bad = owner.get(f"{ADMIN_BUDGETS}{query}").content.decode()
        assert "Ngân sách tháng 12/2026" in bad
        assert "Ngân sách chỉ đặt được cho tháng này và 12 tháng tới." in bad
    unknown_cur = owner.get(f"{ADMIN_BUDGETS}?currency={new_id()}").content.decode()
    assert _extract_hidden(unknown_cur, "currency") == str(vnd)

    # HTML in category name is escaped.
    services.create_category(name="<b>Đậm</b>", flow=CategoryFlow.EXPENSE)
    escaped_html = owner.get(ADMIN_BUDGETS).content.decode()
    assert "&lt;b&gt;Đậm&lt;/b&gt;" in escaped_html
    assert "<b>Đậm</b>" not in escaped_html

    # GET writes nothing.
    outbox_before = SyncChange.objects.count()
    with CaptureQueriesContext(connection) as queries:
        owner.get(ADMIN_BUDGETS)
    assert SyncChange.objects.count() == outbox_before
    assert not any(
        q["sql"].lstrip().upper().startswith(("INSERT", "UPDATE", "DELETE")) for q in queries
    )

    # No Chi category empty state.
    Budget.objects.all().delete()
    Category.objects.filter(flow=CategoryFlow.EXPENSE).delete()
    empty_html = owner.get(ADMIN_BUDGETS).content.decode()
    assert "Chưa có danh mục Chi: thêm ở Tài chính → Danh mục trước." in empty_html
    assert ">Lưu<" not in empty_html


def test_budgets_post_stale_month_rollover_broken_params_and_refused_amount_keeps_typed(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    travel = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Đi lại")
    vnd = currency_id("VND")
    usd = currency_id("USD")

    # Open Dec 2026 page.
    dec_html = owner.get(ADMIN_BUDGETS).content.decode()
    stale_payload = _form_payload(dec_html, overrides={f"amount_{food.pk}": "3000000"})

    # Refused amount: 200, error ONLY in that box's row, nothing saved, typed text & scope kept.
    bad_payload = _form_payload(
        dec_html,
        overrides={f"amount_{food.pk}": "3000000", f"amount_{travel.pk}": "3.000.000"},
        scope="only_this_month",
    )
    outbox_before = SyncChange.objects.count()
    refused = owner.post(ADMIN_BUDGETS, bad_payload)
    assert refused.status_code == 200
    refused_html = refused.content.decode()
    amount_err = (
        "Ngân sách là số dương, ví dụ 3000000, hoặc để trống. "
        "Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ."
    )
    tbody_match = re.search(r"<tbody>(.*?)</tbody>", refused_html, re.DOTALL)
    assert tbody_match is not None
    rows_html = re.findall(r"<tr>.*?</tr>", tbody_match.group(1), re.DOTALL)
    rows_with_err = [row for row in rows_html if amount_err in row]
    assert len(rows_with_err) == 1
    assert f'name="amount_{travel.pk}"' in rows_with_err[0]
    assert re.search(r'value="only_this_month"\s+checked', refused_html) is not None
    assert re.search(r'value="from_here"\s+checked', refused_html) is None
    assert _extract_input_value(refused_html, f"amount_{food.pk}") == "3000000"
    assert _extract_input_value(refused_html, f"amount_{travel.pk}") == "3.000.000"
    assert not Budget.objects.exists()
    assert SyncChange.objects.count() == outbox_before

    # Empty currency token must NOT work for another empty currency.
    usd_html = owner.get(f"{ADMIN_BUDGETS}?currency={usd}").content.decode()
    assert _extract_hidden(usd_html, "pv_state") != _extract_hidden(dec_html, "pv_state")
    swapped = {**stale_payload, "currency": str(usd)}
    swapped_resp = owner.post(ADMIN_BUDGETS, swapped, follow=True)
    assert (
        "Ngân sách đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra "
        "nên chưa lưu gì. Đây là bản mới nhất: xem lại rồi lưu." in swapped_resp.content.decode()
    )
    assert not Budget.objects.exists()

    # Broken or missing month/currency on POST (including YYYY-MM) -> refused and writes nothing.
    for broken in (
        {**stale_payload, "month": ""},
        {**stale_payload, "month": "bad"},
        {**stale_payload, "month": "2026-12"},
        {**stale_payload, "month": "2026-12-15"},
        {**stale_payload, "month": "2026-11-01"},
        {**stale_payload, "month": "2028-01-01"},
        {**stale_payload, "currency": ""},
        {**stale_payload, "currency": "bad"},
        {**stale_payload, "currency": str(new_id())},
    ):
        resp = owner.post(ADMIN_BUDGETS, broken)
        assert resp.status_code in (302, 400)
    assert not Budget.objects.exists()
    assert SyncChange.objects.count() == outbox_before

    # Stale page: another tab saves meanwhile.
    services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=vnd,
        amounts={travel.pk: "500000"},
        only_this_month=False,
    )
    stale_resp = owner.post(ADMIN_BUDGETS, stale_payload, follow=True)
    assert (
        "Ngân sách đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra "
        "nên chưa lưu gì. Đây là bản mới nhất: xem lại rồi lưu." in stale_resp.content.decode()
    )
    assert not Budget.objects.filter(category=food).exists()

    # Page left open across a month's end (Dec 2026 -> Jan 2027) -> "Changed meanwhile".
    fresh_dec = owner.get(ADMIN_BUDGETS).content.decode()
    rollover_payload = _form_payload(fresh_dec, overrides={f"amount_{food.pk}": "2000000"})
    frozen_clock.current = datetime(2027, 1, 1, 10, tzinfo=UTC)
    rollover_resp = owner.post(ADMIN_BUDGETS, rollover_payload, follow=True)
    assert (
        "Ngân sách đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra "
        "nên chưa lưu gì. Đây là bản mới nhất: xem lại rồi lưu." in rollover_resp.content.decode()
    )
    assert not Budget.objects.filter(category=food).exists()


def test_budgets_post_refuses_missing_or_doubled_box_or_scope(owner: Client) -> None:
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    vnd = currency_id("VND")
    services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=vnd,
        amounts={food.pk: "3000000"},
        only_this_month=False,
    )
    html = owner.get(ADMIN_BUDGETS).content.decode()
    base = _form_payload(html)

    missing_box = {k: v for k, v in base.items() if k != f"amount_{food.pk}"}
    doubled_box: dict[str, Any] = {**base, f"amount_{food.pk}": ["3000000", "2000000"]}
    missing_scope = {k: v for k, v in base.items() if k != "scope"}
    doubled_scope: dict[str, Any] = {**base, "scope": ["from_here", "only_this_month"]}

    outbox_before = SyncChange.objects.count()
    for bad in (missing_box, doubled_box, missing_scope, doubled_scope):
        resp = owner.post(ADMIN_BUDGETS, bad, follow=True)
        assert resp.status_code == 200
        assert services.InvalidBudgetValue.public_message in resp.content.decode()
    assert Budget.objects.get(category=food, currency_id=vnd, month=DEC).amount == 3_000_000
    assert SyncChange.objects.count() == outbox_before


def test_budgets_permissions_and_home_box_permissions() -> None:
    user_model = get_user_model()
    cash = make_wallet("Tiền mặt", opened_on=START)
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    book(cash, food, "500000", occurred_on=date(2026, 12, 5))
    services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=currency_id("VND"),
        amounts={food.pk: "100000"},
        only_this_month=False,
    )

    # Staff user with NO finance permissions: 403 on budgets page, no finance box on /admin/.
    no_perm = user_model.objects.create_user(username="staff_no_perm", password="pw", is_staff=True)
    client = Client()
    client.force_login(no_perm)
    assert client.get(ADMIN_BUDGETS).status_code == 403
    assert client.post(ADMIN_BUDGETS, {}).status_code == 403
    home_html = client.get("/admin/").content.decode()
    assert "Vượt ngân sách tháng này" not in home_html

    # Staff user with ONLY view_ledgerentry: read-only GET, sees home box, cannot POST (403).
    view_perm = Permission.objects.get(
        codename="view_ledgerentry", content_type__app_label="finance"
    )
    no_perm.user_permissions.add(view_perm)
    get_resp = client.get(ADMIN_BUDGETS)
    assert get_resp.status_code == 200
    assert ">Lưu<" not in get_resp.content.decode()
    assert client.post(ADMIN_BUDGETS, {}).status_code == 403
    assert "Vượt ngân sách tháng này: Ăn uống." in client.get("/admin/").content.decode()


# --- After saving Chi (add & change) in ledger admin ---------------------------------------


def test_after_saving_chi_notices_add_change_top_child_under_80_other_month_thu_transfer(
    owner: Client,
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    bank = make_wallet("Ngân hàng", opened_on=START)
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    coffee = services.create_category(name="Cà phê", flow=CategoryFlow.EXPENSE, parent_id=food.pk)
    salary = Category.objects.get(flow=CategoryFlow.INCOME, name="Lương")
    vnd = currency_id("VND")

    services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=vnd,
        amounts={food.pk: "1000000", coffee.pk: "500000"},
        only_this_month=False,
    )

    def _add(payload: dict[str, str]) -> tuple[Any, list[tuple[int, str]]]:
        resp = owner.post(
            "/admin/finance/ledgerentry/add/", {"pv_mode": "PUBLIC", **payload}, follow=True
        )
        msgs = [(m.level, str(m)) for m in resp.context["messages"]]
        return resp, msgs

    # Under 80% -> no budget notice.
    _, msgs = _add(
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "100000",
            "category": str(coffee.pk),
            "occurred_on": "2026-12-02",
            "note": "A",
        }
    )
    assert not any("đã chi" in text for _, text in msgs)

    # Child reaches 80% (400k / 500k) -> info for child only; top is at 40% so none for top.
    _, msgs = _add(
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "300000",
            "category": str(coffee.pk),
            "occurred_on": "2026-12-03",
            "note": "B",
        }
    )
    budget_msgs = [(lvl, t) for lvl, t in msgs if "đã chi" in t]
    assert (
        "Ăn uống \u203a Cà phê tháng 12/2026: đã chi 400 000 trên 500 000 VND, còn 100 000."
        in budget_msgs[0][1]
    )
    assert budget_msgs == [
        (20, "Ăn uống \u203a Cà phê tháng 12/2026: đã chi 400 000 trên 500 000 VND, còn 100 000.")
    ]

    # Add on coffee: child OVER (600k/500k -> warning 30) and top at 100% (1M/1M -> info 20).
    book(cash, food, "400000", occurred_on=date(2026, 12, 4))  # total food now 800k
    _, msgs = _add(
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "200000",
            "category": str(coffee.pk),
            "occurred_on": "2026-12-05",
            "note": "C",
        }
    )
    budget_msgs = [(lvl, t) for lvl, t in msgs if "đã chi" in t]
    assert budget_msgs == [
        (30, "Ăn uống \u203a Cà phê tháng 12/2026: đã chi 600 000 trên 500 000 VND, vượt 100 000."),
        (20, "Ăn uống tháng 12/2026: đã chi 1 000 000 trên 1 000 000 VND, vừa hết."),
    ]

    # Change an existing entry on top category (adds 50k -> top over 1 050 000, one line).
    entry = LedgerEntry.objects.get(note="C")
    change_page = owner.get(f"/admin/finance/ledgerentry/{entry.pk}/change/").content.decode()
    pv_state = _extract_hidden(change_page, "pv_state")
    change_resp = owner.post(
        f"/admin/finance/ledgerentry/{entry.pk}/change/",
        {
            "pv_mode": "PUBLIC",
            "pv_state": pv_state,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "250000",
            "category": str(food.pk),
            "occurred_on": "2026-12-05",
            "note": "C",
        },
        follow=True,
    )
    change_msgs = [(m.level, str(m)) for m in change_resp.context["messages"] if "đã chi" in str(m)]
    assert change_msgs == [
        (30, "Ăn uống tháng 12/2026: đã chi 1 050 000 trên 1 000 000 VND, vượt 50 000.")
    ]

    # Another month (Nov) speaks of 11/2026 when Nov has a budget.
    Budget.objects.create(
        category=food, currency_id=vnd, month=NOV, amount=100_000, month_amount=None
    )
    _, nov_msgs = _add(
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "90000",
            "category": str(food.pk),
            "occurred_on": "2026-11-15",
            "note": "Nov",
        }
    )
    assert [(lvl, t) for lvl, t in nov_msgs if "đã chi" in t] == [
        (20, "Ăn uống tháng 11/2026: đã chi 90 000 trên 100 000 VND, còn 10 000.")
    ]

    # Thu and transfer produce NO budget line.
    _, thu_msgs = _add(
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(cash.pk),
            "amount": "5000000",
            "category": str(salary.pk),
            "occurred_on": "2026-12-06",
            "note": "L",
        }
    )
    assert not any("đã chi" in t for _, t in thu_msgs)
    _, tr_msgs = _add(
        {
            "flow": LedgerFlow.TRANSFER,
            "wallet": str(cash.pk),
            "to_wallet": str(bank.pk),
            "amount": "500000",
            "occurred_on": "2026-12-07",
            "note": "T",
        }
    )
    assert not any("đã chi" in t for _, t in tr_msgs)


# --- Home page box: 0, 1, 5, 7 passed ------------------------------------------------------


def test_home_page_box_none_one_five_and_seven_passed(owner: Client) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    vnd = currency_id("VND")
    # None passed -> no box.
    assert 'id="finance-module"' not in owner.get("/admin/").content.decode()

    cats = [make_category(f"Danh mục {i}") for i in range(1, 8)]
    for count, expected_tail in ((1, "."), (5, "."), (7, " và 2 danh mục khác.")):
        for c in cats[:count]:
            if not Budget.objects.filter(category=c).exists():
                book(cash, c, "200000", occurred_on=date(2026, 12, 5))
                services.set_budgets(
                    mode=PUBLIC,
                    now=NOW,
                    month=DEC,
                    currency_id=vnd,
                    amounts={c.pk: "100000"},
                    only_this_month=False,
                )
        html = owner.get("/admin/").content.decode()
        assert 'id="finance-module"' in html
        shown = ", ".join(c.name for c in cats[: min(count, 5)])
        assert f"Vượt ngân sách tháng này: {shown}{expected_tail}" in html
        assert "200 000" not in html
        assert "100 000" not in html


# --- Report: two columns for kind Tháng only, "—" without budget and on Chung, per currency -


def test_report_month_has_budget_columns_other_kinds_and_api_do_not(owner: Client) -> None:
    vnd = currency_id("VND")
    usd = currency_id("USD")
    vnd_w = make_wallet("Tiền mặt", currency_id=vnd, opened_on=START)
    usd_w = make_wallet("Ví USD", currency_id=usd, opened_on=START)
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    coffee = services.create_category(name="Cà phê", flow=CategoryFlow.EXPENSE, parent_id=food.pk)
    travel = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Đi lại")

    book(vnd_w, food, "400000", occurred_on=date(2026, 12, 2))
    book(vnd_w, coffee, "600000", occurred_on=date(2026, 12, 3))
    book(vnd_w, travel, "200000", occurred_on=date(2026, 12, 4))
    book(usd_w, food, "30.00", occurred_on=date(2026, 12, 5))

    services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=vnd,
        amounts={food.pk: "1200000"},
        only_this_month=False,
    )
    services.set_budgets(
        mode=PUBLIC,
        now=NOW,
        month=DEC,
        currency_id=usd,
        amounts={food.pk: "25.00"},
        only_this_month=False,
    )

    month_html = owner.get(f"{ADMIN_REPORT}?kind=month&month=2026-12").content.decode()
    assert '<th scope="col">Ngân sách</th>' in month_html
    assert '<th scope="col">Còn lại</th>' in month_html
    assert "1 200 000 VND" in month_html
    assert "Sắp hết, còn 200 000" in month_html
    assert "25.00 USD" in month_html
    assert "Vượt 5.00" in month_html
    # "Chung" row has "—" for budget and left.
    chung_match = re.search(r"Chung.*?</tr>", month_html, re.DOTALL)
    assert chung_match is not None
    assert chung_match.group(0).count("<td>—</td>") == 2

    # Non-month kinds do NOT have the two budget columns.
    for query in (
        "?kind=week&date=2026-12-10",
        "?kind=months&from=2026-11&to=2026-12",
        "?kind=year&year=2026",
    ):
        other_html = owner.get(f"{ADMIN_REPORT}{query}").content.decode()
        assert '<th scope="col">Ngân sách</th>' not in other_html
        assert '<th scope="col">Còn lại</th>' not in other_html

    # Report API response does NOT change.
    api_resp = owner.get("/api/ledger/report?kind=month&month=2026-12")
    assert api_resp.status_code == 200
    expense_line = api_resp.json()["currencies"][0]["expense"][0]
    assert set(expense_line.keys()) == {"category_id", "name", "amount", "share", "children"}


# --- API tests: shape, 400, 404, 422, all or none, PUBLIC == PRIVATE -----------------------


def test_api_budgets_get_put_shape_errors_and_all_or_none(owner: Client) -> None:
    vnd = currency_id("VND")
    cash = make_wallet("Tiền mặt", currency_id=vnd, opened_on=START)
    food = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Ăn uống")
    travel = Category.objects.get(flow=CategoryFlow.EXPENSE, name="Đi lại")
    salary = Category.objects.get(flow=CategoryFlow.INCOME, name="Lương")
    book(cash, food, "1200000", occurred_on=date(2026, 12, 3))
    book(cash, food, "800000", occurred_on=date(2026, 11, 15))

    # GET default: this month, VND, editable True.
    get_resp = owner.get(API_BUDGETS)
    assert get_resp.status_code == 200
    body = get_resp.json()
    assert body["month"] == "2026-12-01"
    assert body["currency"] == {"id": str(vnd), "code": "VND", "minor_units": 0}
    assert body["editable"] is True
    assert set(body.keys()) == {"month", "currency", "editable", "budgets", "total"}
    food_row = next(r for r in body["budgets"] if r["category_id"] == str(food.pk))
    assert food_row == {
        "category_id": str(food.pk),
        "name": "Ăn uống",
        "parent_id": None,
        "amount": None,
        "only_this_month": False,
        "spent": "1200000",
        "left": None,
        "state": None,
        "spent_before": "800000",
    }

    # Past month -> editable False.
    past_resp = owner.get(f"{API_BUDGETS}?month=2026-11")
    assert past_resp.status_code == 200
    assert past_resp.json()["editable"] is False

    # PUT sets only named categories and returns the same shape.
    put_resp = owner.put(
        API_BUDGETS,
        data=json.dumps(
            {
                "month": "2026-12-01",
                "currency": str(vnd),
                "only_this_month": False,
                "budgets": [{"category": str(food.pk), "amount": "3000000"}],
            }
        ),
        content_type="application/json",
    )
    assert put_resp.status_code == 200
    put_body = put_resp.json()
    put_food = next(r for r in put_body["budgets"] if r["category_id"] == str(food.pk))
    assert put_food["amount"] == "3000000"
    assert put_food["left"] == "1800000"
    assert put_food["state"] == "ok"
    assert put_body["total"] == {
        "amount": "3000000",
        "spent": "1200000",
        "left": "1800000",
        "state": "ok",
        "spent_before": "800000",
    }

    # PUT with only_this_month=True returns true, leaves next month and unnamed categories intact.
    only_feb = owner.put(
        API_BUDGETS,
        data=json.dumps(
            {
                "month": "2027-02-01",
                "currency": str(vnd),
                "only_this_month": True,
                "budgets": [{"category": str(travel.pk), "amount": "900000"}],
            }
        ),
        content_type="application/json",
    )
    assert only_feb.status_code == 200
    feb_rows = {row["category_id"]: row for row in only_feb.json()["budgets"]}
    assert feb_rows[str(travel.pk)]["amount"] == "900000"
    assert feb_rows[str(travel.pk)]["only_this_month"] is True
    assert feb_rows[str(food.pk)]["amount"] == "3000000"  # unnamed category untouched!
    mar_rows = {
        row["category_id"]: row
        for row in owner.get(f"{API_BUDGETS}?month=2027-03").json()["budgets"]
    }
    assert mar_rows[str(travel.pk)]["amount"] is None
    assert mar_rows[str(travel.pk)]["only_this_month"] is False
    assert mar_rows[str(food.pk)]["amount"] == "3000000"

    # Same answer in PRIVATE mode.
    unlock(owner)
    assert owner.get(API_BUDGETS).json() == put_body

    # 400 cases: bad GET month, past PUT month, 13 ahead, non-first day, Thu category, bad amount.
    assert owner.get(f"{API_BUDGETS}?month=bad").status_code == 400
    assert owner.get(f"{API_BUDGETS}?month=2026-12-15").status_code == 400
    assert owner.get(f"{API_BUDGETS}?month=2028-01").status_code == 400
    for bad_put in (
        {
            "month": "2026-11-01",
            "currency": str(vnd),
            "only_this_month": False,
            "budgets": [{"category": str(food.pk), "amount": "100"}],
        },
        {
            "month": "2028-01-01",
            "currency": str(vnd),
            "only_this_month": False,
            "budgets": [{"category": str(food.pk), "amount": "100"}],
        },
        {
            "month": "2026-12-15",
            "currency": str(vnd),
            "only_this_month": False,
            "budgets": [{"category": str(food.pk), "amount": "100"}],
        },
        {
            "month": "2026-12-01",
            "currency": str(vnd),
            "only_this_month": False,
            "budgets": [{"category": str(salary.pk), "amount": "100"}],
        },
        {
            "month": "2026-12-01",
            "currency": str(vnd),
            "only_this_month": False,
            "budgets": [
                {"category": str(travel.pk), "amount": "100"},
                {"category": str(food.pk), "amount": "0"},
            ],
        },
    ):
        resp = owner.put(API_BUDGETS, data=json.dumps(bad_put), content_type="application/json")
        assert resp.status_code == 400
    # All-or-none: travel was NOT saved for Dec when food had "0".
    assert not Budget.objects.filter(category=travel, month=DEC).exists()

    # 404 cases: unknown currency, unknown category.
    assert owner.get(f"{API_BUDGETS}?currency={new_id()}").status_code == 404
    assert (
        owner.put(
            API_BUDGETS,
            data=json.dumps(
                {
                    "month": "2026-12-01",
                    "currency": str(new_id()),
                    "only_this_month": False,
                    "budgets": [{"category": str(food.pk), "amount": "100"}],
                }
            ),
            content_type="application/json",
        ).status_code
        == 404
    )
    assert (
        owner.put(
            API_BUDGETS,
            data=json.dumps(
                {
                    "month": "2026-12-01",
                    "currency": str(vnd),
                    "only_this_month": False,
                    "budgets": [{"category": str(new_id()), "amount": "100"}],
                }
            ),
            content_type="application/json",
        ).status_code
        == 404
    )

    # 422 cases: duplicate category in one body, numeric amount, missing month/currency.
    for unprocessable in (
        {
            "month": "2026-12-01",
            "currency": str(vnd),
            "only_this_month": False,
            "budgets": [
                {"category": str(food.pk), "amount": "1000000"},
                {"category": str(food.pk), "amount": "2000000"},
            ],
        },
        {
            "month": "2026-12-01",
            "currency": str(vnd),
            "only_this_month": False,
            "budgets": [{"category": str(food.pk), "amount": 1000000}],
        },
        {"currency": str(vnd), "only_this_month": False, "budgets": []},
        {"month": "2026-12-01", "only_this_month": False, "budgets": []},
    ):
        resp = owner.put(
            API_BUDGETS, data=json.dumps(unprocessable), content_type="application/json"
        )
        assert resp.status_code == 422
