"""HTTP tests for repeats admin, 'Cần xem lại', 'Sửa rồi ghi', home box, source filter and API."""

from __future__ import annotations

import html as html_lib
import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from django.contrib.admin.helpers import ACTION_CHECKBOX_NAME
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils.html import escape
from pytest_django.asserts import assertContains

from apps.finance import services
from apps.finance.models import (
    LEDGER_AMOUNT_MESSAGE,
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
    PUBLIC,
    book,
    currency_id,
    make_category,
    make_wallet,
    receive_recurring,
)
from apps.vault import services as vault
from apps.vault.admin_kit import STALE_DELETE_MESSAGE, STALE_FORM_MESSAGE
from apps.vault.models import SyncChange
from shared.ids import new_id
from tests.helpers import change_token, delete_token, make_owner_client, unlock


class _FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def now(self) -> datetime:
        return self.current


pytestmark = pytest.mark.django_db

START = date(2025, 1, 1)
JAN_5 = date(2027, 1, 5)
ADMIN_RECURRING = "/admin/finance/recurring/"
ADMIN_LEDGER = "/admin/finance/ledgerentry/"
ADMIN_REVIEW = "/admin/finance/ledgerentry/review/"
API_RECURRING = "/api/recurring"
API_REVIEW = "/api/ledger/review"
API_LEDGER = "/api/ledger"
JSON = "application/json"


def _at(day: date, hour: int = 2) -> datetime:
    return datetime(day.year, day.month, day.day, hour, 0, tzinfo=UTC)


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


def _forms(page_html: str) -> list[str]:
    return re.findall(r"<form\b[^>]*>.*?</form>", page_html, re.DOTALL | re.IGNORECASE)


def _form_action(form_html: str) -> str:
    match = re.search(r'<form\b[^>]*action="([^"]*)"', form_html, re.IGNORECASE)
    assert match is not None, f"missing action in {form_html[:120]}"
    return html_lib.unescape(match.group(1))


def _hidden_fields(form_html: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for match in re.finditer(
        r'<input\b[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"',
        form_html,
        re.IGNORECASE,
    ):
        found[match.group(1)] = html_lib.unescape(match.group(2))
    return found


def _input_value(form_html: str, name: str) -> str:
    match = re.search(
        rf'<input\b[^>]*name="{re.escape(name)}"[^>]*value="([^"]*)"',
        form_html,
        re.IGNORECASE,
    )
    assert match is not None, f"missing input {name}"
    return html_lib.unescape(match.group(1))


def _link_with_text(page_html: str, text: str) -> str:
    match = re.search(
        rf'<a\b[^>]*href="([^"]+)"[^>]*>{re.escape(text)}</a>',
        page_html,
        re.IGNORECASE,
    )
    assert match is not None, f"missing link {text!r}"
    return html_lib.unescape(match.group(1))


def _review_row_form(page_html: str, *, button_value: str) -> str:
    for form in _forms(page_html):
        if f'value="{button_value}"' in form and f'action="{ADMIN_REVIEW}"' in form:
            return form
    raise AssertionError(f"missing review form with action value {button_value!r}")


# --- Walk-throughs 6, 7 and 8 + every spec text -------------------------------------------


def test_walkthrough_6_7_and_8_home_box_and_budget_lines(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    bank = make_wallet("Ngân hàng A", opened_on=START, opening_balance="20000000")
    housing = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    utilities = make_category("Điện nước", flow=CategoryFlow.EXPENSE)

    # Walk-through 6: Add "Tiền nhà" via admin form (checking every spec help text too).
    add_page = owner.get(f"{ADMIN_RECURRING}add/")
    assert add_page.status_code == 200
    form = add_page.context["adminform"].form
    assert form["name"].help_text == "Ví dụ: Tiền nhà. Cũng là ghi chú của giao dịch."
    assert form["amount"].help_text == "Để trống nếu mỗi lần một khác, ví dụ tiền điện."
    assert [v for v, _ in form.fields["unit"].choices] == ["week", "month", "year"]
    assert form["unit"].value() == "month"
    assert form["every"].value() == 1
    assert form["every"].help_text == "1: kỳ nào cũng có. 3 với Mỗi tháng: ba tháng một lần."
    assert form["first_on"].help_text == (
        "Ví dụ: 29/12/2026. Các lần sau tính từ ngày này. Ngày 31 thì tháng ngắn dùng ngày cuối "
        "tháng. Ngày đã qua cũng được: app chỉ nhắc từ hôm nay."
    )
    assert form["last_on"].help_text == (
        "Ví dụ: 29/12/2026. Để trống nếu chưa biết khi nào hết. Ví dụ trả góp: ngày của lần cuối."
    )

    created = owner.post(
        f"{ADMIN_RECURRING}add/",
        {
            "name": "Tiền nhà",
            "flow": "expense",
            "wallet": str(bank.pk),
            "amount": "4000000",
            "category": str(housing.pk),
            "to_wallet": "",
            "unit": "month",
            "every": "1",
            "first_on": "2027-01-05",
            "last_on": "",
        },
        follow=True,
    )
    assert created.status_code == 200
    assert Recurring.objects.filter(name="Tiền nhà").exists()

    # Set a budget of 3 500 000 on housing for Jan 2027 so "Ghi" triggers the over-budget line.
    services.set_budgets(
        mode=PUBLIC,
        now=_at(JAN_5),
        month=date(2027, 1, 1),
        currency_id=currency_id("VND"),
        amounts={housing.pk: "3500000"},
    )

    # On 05/01/2027: home box has "1 khoản cần xem lại." with link to review page.
    frozen_clock.current = _at(JAN_5)
    home = owner.get("/admin/")
    assert home.status_code == 200
    home_html = home.content.decode()
    assert "Tài chính" in home_html
    review_url = _link_with_text(home_html, "1 khoản cần xem lại.")
    assert review_url == ADMIN_REVIEW

    # Ledger changelist shows "Cần xem lại (1)".
    ledger_list = owner.get(ADMIN_LEDGER).content.decode()
    assert _link_with_text(ledger_list, "Cần xem lại (1)") == ADMIN_REVIEW

    # Review page shows the row with "05/01/2027", "Tiền nhà", amount filled in, "Ghi".
    review_page = owner.get(review_url)
    assert review_page.status_code == 200
    review_html = review_page.content.decode()
    assert "Khoản đến hạn" in review_html
    assert "05/01/2027" in review_html
    assert "Tiền nhà" in review_html
    row_form = _review_row_form(review_html, button_value="record")
    assert _input_value(row_form, "amount") == "4000000"

    # Press "Ghi": transaction of 05/01/2027 created, message + budget warning shown!
    post_data = {
        **_hidden_fields(row_form),
        "amount": _input_value(row_form, "amount"),
        "action": "record",
    }
    recorded = owner.post(_form_action(row_form), post_data, follow=True)
    assert recorded.status_code == 200
    recorded_html = recorded.content.decode()
    assert "Đã ghi “Tiền nhà” ngày 05/01/2027." in recorded_html
    assert "đã chi 4 000 000 trên 3 500 000 VND, vượt 500 000." in recorded_html
    assert "Không có khoản nào cần xem lại." in recorded_html
    entry = LedgerEntry.objects.get(note="Tiền nhà")
    assert (entry.occurred_on, entry.amount, entry.source) == (
        JAN_5,
        4_000_000,
        LedgerSource.REPEAT,
    )

    # Walk-through 7: Electricity without amount -> type 612000 in row and press "Ghi".
    services.create_recurring(
        mode=PUBLIC,
        now=_at(date(2027, 1, 1)),
        name="Tiền điện",
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=utilities.pk,
        amount=None,
        first_on=JAN_5,
    )
    elec_html = owner.get(ADMIN_REVIEW).content.decode()
    elec_form = _review_row_form(elec_html, button_value="record")
    assert _input_value(elec_form, "amount") == ""
    elec_done = owner.post(
        _form_action(elec_form),
        {**_hidden_fields(elec_form), "amount": "612000", "action": "record"},
        follow=True,
    )
    assert elec_done.status_code == 200
    assert "Đã ghi “Tiền điện” ngày 05/01/2027." in elec_done.content.decode()
    assert LedgerEntry.objects.get(note="Tiền điện").amount == 612_000

    # Walk-through 8: Bank mail / manual transaction already entered -> look-alike & take.
    frozen_clock.current = _at(date(2027, 2, 5))
    existing = services.create_ledger_entry(
        mode=PUBLIC,
        now=_at(date(2027, 2, 5)),
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=housing.pk,
        amount="4000000",
        occurred_on=date(2027, 2, 5),
        note="Tiền nhà tháng 2",
    )
    entries_before = LedgerEntry.objects.count()
    feb_html = owner.get(ADMIN_REVIEW).content.decode()
    assert "Đã có giao dịch giống vậy: 05/02/2027 · 4 000 000 VND · Tiền nhà tháng 2" in feb_html
    take_form = _review_row_form(feb_html, button_value="take")
    taken = owner.post(
        _form_action(take_form),
        {**_hidden_fields(take_form), "action": "take"},
        follow=True,
    )
    assert taken.status_code == 200
    assert "Đã gắn với giao dịch có sẵn." in taken.content.decode()
    assert LedgerEntry.objects.count() == entries_before
    existing.refresh_from_db()
    assert existing.source == LedgerSource.MANUAL


# --- "Sửa rồi ghi", stale states, missing/duplicated POST, escaping, 140 rows --------------


def test_edit_then_record_happy_path_refusal_keeps_typed_and_stale_guards(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    w1 = make_wallet("Ngân hàng A", opened_on=START)
    w2 = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    frozen_clock.current = _at(JAN_5)
    repeat = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w1.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )

    review_html = owner.get(ADMIN_REVIEW).content.decode()
    edit_url = _link_with_text(review_html, "Sửa rồi ghi")
    assert f"repeat={repeat.pk}" in edit_url
    assert "due=2027-01-05" in edit_url
    assert "state=" in edit_url

    # Missing token or missing param never falls through to an ordinary add!
    for bad_url in (
        f"{ADMIN_LEDGER}add/?repeat={repeat.pk}&due=2027-01-05",
        f"{ADMIN_LEDGER}add/?repeat={repeat.pk}",
        f"{ADMIN_LEDGER}add/?due=2027-01-05&state=wrong",
        f"{ADMIN_LEDGER}add/?repeat={new_id()}&due=2027-01-05&state=wrong",
    ):
        resp = owner.get(bad_url)
        assert resp.status_code == 302
        assert resp["Location"] == ADMIN_REVIEW
        followed = owner.get(bad_url, follow=True).content.decode()
        assert services.TurnChangedMeanwhile.public_message in followed

    # Open the valid prefilled add form: GET writes nothing and all fields are filled in.
    changes_before_get = SyncChange.objects.count()
    add_resp = owner.get(edit_url)
    assert add_resp.status_code == 200
    assert SyncChange.objects.count() == changes_before_get
    assert LedgerEntry.objects.count() == 0
    assert RecurringTurn.objects.count() == 0
    add_html = add_resp.content.decode()
    add_form = add_resp.context["adminform"].form
    assert add_form["note"].value() == "Tiền nhà"
    assert add_form["amount"].value() == "4000000"
    assert str(add_form["wallet"].value()) == str(w1.pk)
    assert str(add_form["category"].value()) == str(cat.pk)
    assert str(add_form["occurred_on"].value()) == "2027-01-05"
    hidden = _hidden_fields(add_html)
    assert hidden["pv_repeat"] == str(repeat.pk)
    assert hidden["pv_due"] == "2027-01-05"
    assert hidden["pv_repeat_state"]

    # Refusal on the add form keeps what the user typed and writes nothing.
    bad_post = owner.post(
        edit_url,
        {
            "flow": "expense",
            "wallet": str(w2.pk),
            "amount": "0",
            "category": str(cat.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": "2027-01-04",
            "note": "Ghi chú đã sửa",
            "pv_repeat": hidden["pv_repeat"],
            "pv_due": hidden["pv_due"],
            "pv_repeat_state": hidden["pv_repeat_state"],
        },
    )
    assert bad_post.status_code == 200
    bad_html = bad_post.content.decode()
    assert LEDGER_AMOUNT_MESSAGE in bad_html
    assert 'value="Ghi chú đã sửa"' in bad_html
    assert LedgerEntry.objects.count() == 0

    # Posting WITHOUT pv_repeat_state or with duplicated hidden fields never falls through!
    for bad_repeat_post in (
        {
            "flow": "expense",
            "wallet": str(w2.pk),
            "amount": "4100000",
            "category": str(cat.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": "2027-01-04",
            "note": "Không có token",
            "pv_repeat": hidden["pv_repeat"],
            "pv_due": hidden["pv_due"],
        },
        {
            "flow": "expense",
            "wallet": str(w2.pk),
            "amount": "4100000",
            "category": str(cat.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": "2027-01-04",
            "note": "Trùng token",
            "pv_repeat": [hidden["pv_repeat"], hidden["pv_repeat"]],
            "pv_due": hidden["pv_due"],
            "pv_repeat_state": hidden["pv_repeat_state"],
        },
        {
            "flow": "expense",
            "wallet": str(w2.pk),
            "amount": "4100000",
            "category": str(cat.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": "2027-01-04",
            "note": "Trùng state",
            "pv_repeat": hidden["pv_repeat"],
            "pv_due": hidden["pv_due"],
            "pv_repeat_state": [hidden["pv_repeat_state"], hidden["pv_repeat_state"]],
        },
    ):
        bad_tok_resp = owner.post(edit_url, bad_repeat_post, follow=True)
        assert bad_tok_resp.redirect_chain[-1][0] == ADMIN_REVIEW
        assert services.TurnChangedMeanwhile.public_message in bad_tok_resp.content.decode()
    assert LedgerEntry.objects.count() == 0

    # Set a budget so saving "Sửa rồi ghi" also shows the budget line.
    services.set_budgets(
        mode=PUBLIC,
        now=_at(JAN_5),
        month=date(2027, 1, 1),
        currency_id=currency_id("VND"),
        amounts={cat.pk: "4000000"},
    )

    # Valid save with changed wallet, day, amount -> settles row and redirects to review!
    valid_payload = {
        "flow": "expense",
        "wallet": str(w2.pk),
        "amount": "4100000",
        "category": str(cat.pk),
        "to_wallet": "",
        "to_amount": "",
        "occurred_on": "2027-01-04",
        "note": "Tiền nhà + phí",
        "pv_repeat": hidden["pv_repeat"],
        "pv_due": hidden["pv_due"],
        "pv_repeat_state": hidden["pv_repeat_state"],
    }
    saved = owner.post(edit_url, valid_payload, follow=True)
    assert saved.redirect_chain[-1][0] == ADMIN_REVIEW
    saved_html = saved.content.decode()
    assert "Đã ghi “Tiền nhà” ngày 05/01/2027." in saved_html
    assert "đã chi 4 100 000 trên 4 000 000 VND, vượt 100 000." in saved_html
    entry = LedgerEntry.objects.get()
    assert (entry.wallet_id, entry.occurred_on, entry.amount, entry.source) == (
        w2.pk,
        date(2027, 1, 4),
        4_100_000,
        LedgerSource.REPEAT,
    )

    # Sending the exact same add form a SECOND time is refused and writes nothing!
    twice = owner.post(edit_url, valid_payload, follow=True)
    assert twice.redirect_chain[-1][0] == ADMIN_REVIEW
    assert services.TurnChangedMeanwhile.public_message in twice.content.decode()
    assert LedgerEntry.objects.count() == 1

    # Schedule changed meanwhile before saving "Sửa rồi ghi" -> refused, writes nothing.
    r2 = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Internet",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w1.pk,
        category_id=cat.pk,
        amount="250000",
        first_on=JAN_5,
    )
    edit_url2 = _link_with_text(owner.get(ADMIN_REVIEW).content.decode(), "Sửa rồi ghi")
    hidden2 = _hidden_fields(owner.get(edit_url2).content.decode())
    services.update_recurring(
        r2.pk, mode=PUBLIC, now=_at(JAN_5), changes={"first_on": date(2027, 1, 10)}
    )
    stale_save = owner.post(
        edit_url2,
        {
            "flow": "expense",
            "wallet": str(w1.pk),
            "amount": "250000",
            "category": str(cat.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": "2027-01-05",
            "note": "Internet",
            "pv_repeat": hidden2["pv_repeat"],
            "pv_due": hidden2["pv_due"],
            "pv_repeat_state": hidden2["pv_repeat_state"],
        },
        follow=True,
    )
    assert stale_save.redirect_chain[-1][0] == ADMIN_REVIEW
    assert services.TurnChangedMeanwhile.public_message in stale_save.content.decode()
    assert LedgerEntry.objects.count() == 1


def test_review_page_stale_row_edited_lookalike_refusal_keeps_typed_and_bad_posts(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    w = make_wallet("Ngân hàng A", opened_on=START)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    frozen_clock.current = _at(JAN_5)
    repeat = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="<b>Tiền nhà</b>",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )
    suggested = services.create_ledger_entry(
        mode=PUBLIC,
        now=_at(JAN_5),
        flow=LedgerFlow.EXPENSE,
        wallet_id=w.pk,
        category_id=cat.pk,
        amount="4000000",
        occurred_on=JAN_5,
        note="<b>Ghi chú</b>",
    )

    # GET writes nothing and escapes HTML.
    changes_before = SyncChange.objects.count()
    page = owner.get(ADMIN_REVIEW)
    assert page.status_code == 200
    assert SyncChange.objects.count() == changes_before
    page_html = page.content.decode()
    assert "<b>Tiền nhà</b>" not in page_html
    assert "&lt;b&gt;Tiền nhà&lt;/b&gt;" in page_html
    assert "<b>Ghi chú</b>" not in page_html
    assert "&lt;b&gt;Ghi chú&lt;/b&gt;" in page_html

    # Refusal on "Ghi" keeps typed value and writes nothing.
    rec_form = _review_row_form(page_html, button_value="record")
    bad_amt = owner.post(
        ADMIN_REVIEW,
        {**_hidden_fields(rec_form), "amount": "12abc", "action": "record"},
    )
    assert bad_amt.status_code == 200
    bad_html = bad_amt.content.decode()
    assert LEDGER_AMOUNT_MESSAGE in bad_html
    assert 'value="12abc"' in bad_html
    assert RecurringTurn.objects.count() == 0

    # POST with missing field or duplicated field is refused and writes nothing.
    base = _hidden_fields(rec_form)
    for bad_payload in (
        {"due_on": base["due_on"], "pv_state": base["pv_state"], "action": "skip"},
        {**base, "action": ["skip", "skip"]},
        {**base, "pv_state": [base["pv_state"], base["pv_state"]], "action": "skip"},
        {**base, "amount": ["100", "200"], "action": "record"},
    ):
        resp = owner.post(ADMIN_REVIEW, bad_payload, follow=True)
        assert resp.status_code == 200
        assert RecurringTurn.objects.count() == 0

    # Suggested transaction edited meanwhile -> "The suggested transaction changed".
    take_form = _review_row_form(page_html, button_value="take")
    take_hidden = _hidden_fields(take_form)
    services.update_ledger_entry(
        suggested.pk, mode=PUBLIC, now=_at(JAN_5), changes={"note": "Đã sửa ghi chú"}
    )
    edited_resp = owner.post(ADMIN_REVIEW, {**take_hidden, "action": "take"}, follow=True)
    assert services.SuggestedEntryChanged.public_message in edited_resp.content.decode()
    assert RecurringTurn.objects.count() == 0

    # Suggested transaction deleted meanwhile -> refusal text, nothing written.
    before_del_html = owner.get(ADMIN_REVIEW).content.decode()
    del_take_form = _review_row_form(before_del_html, button_value="take")
    del_take_hidden = _hidden_fields(del_take_form)
    services.delete_ledger_entry(suggested.pk, mode=PUBLIC)
    changes_after_del = SyncChange.objects.count()
    deleted_resp = owner.post(ADMIN_REVIEW, {**del_take_hidden, "action": "take"}, follow=True)
    assert services.SuggestedEntryChanged.public_message in deleted_resp.content.decode()
    assert RecurringTurn.objects.count() == 0
    assert SyncChange.objects.count() == changes_after_del

    # Stale row (repeat edited meanwhile) -> "Settled or changed meanwhile".
    fresh_html = owner.get(ADMIN_REVIEW).content.decode()
    fresh_form = _review_row_form(fresh_html, button_value="skip")
    fresh_hidden = _hidden_fields(fresh_form)
    services.update_recurring(repeat.pk, mode=PUBLIC, now=_at(JAN_5), changes={"amount": "4500000"})
    stale_resp = owner.post(ADMIN_REVIEW, {**fresh_hidden, "action": "skip"}, follow=True)
    assert services.TurnChangedMeanwhile.public_message in stale_resp.content.decode()
    assert RecurringTurn.objects.count() == 0

    # Fresh skip works and shows exact message.
    fresh_form2 = _review_row_form(owner.get(ADMIN_REVIEW).content.decode(), button_value="skip")
    skipped = owner.post(
        ADMIN_REVIEW, {**_hidden_fields(fresh_form2), "action": "skip"}, follow=True
    )
    assert "Đã bỏ qua lần này." in skipped.content.decode()
    assert RecurringTurn.objects.get().state == TurnState.SKIPPED


def test_review_page_140_rows_and_coming_section(owner: Client, frozen_clock: _FakeClock) -> None:
    w = make_wallet("Ngân hàng A", opened_on=START)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    start_day = date(2025, 1, 1)
    services.create_recurring(
        mode=PUBLIC,
        now=_at(start_day),
        name="Hằng tuần",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w.pk,
        category_id=cat.pk,
        amount="50000",
        unit=RepeatUnit.WEEK,
        every=1,
        first_on=start_day,
    )
    # 140 due days: start_day + 0..139 weeks.
    day_140 = start_day + timedelta(days=7 * 139)
    frozen_clock.current = _at(day_140)
    # Also add a coming repeat 3 days later and one 8 days later.
    services.create_recurring(
        mode=PUBLIC,
        now=_at(day_140),
        name="Sắp đến",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w.pk,
        category_id=cat.pk,
        amount="100000",
        first_on=day_140 + timedelta(days=3),
    )
    services.create_recurring(
        mode=PUBLIC,
        now=_at(day_140),
        name="Chưa đến",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w.pk,
        category_id=cat.pk,
        amount="100000",
        first_on=day_140 + timedelta(days=8),
    )
    html = owner.get(ADMIN_REVIEW).content.decode()
    assert "Đang hiện 100 khoản cũ nhất trong 140." in html
    assert "Sắp tới" in html
    assert "Sắp đến" in html
    assert "Chưa đến" not in html


# --- RecurringAdmin list, change page turns, ?turns=all, Nhắc lại, stale delete, filters ---


def test_recurring_admin_list_turns_reopen_stale_delete_category_guard_and_source_filter(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    w_vnd = make_wallet("Ngân hàng A", opened_on=START)
    w_usd = make_wallet("Ví USD", opened_on=START, currency_id=currency_id("USD"))
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)

    # Form validation errors on add: empty name, 0 & 13, last < first, same wallet, other currency.
    for bad_data, expected in (
        (
            {
                "name": "   ",
                "flow": "expense",
                "wallet": str(w_vnd.pk),
                "category": str(cat.pk),
                "unit": "month",
                "every": "1",
                "first_on": "2026-01-05",
            },
            "Tên cần có chữ hoặc số, tối đa 200 ký tự.",
        ),
        (
            {
                "name": "a" * 201,
                "flow": "expense",
                "wallet": str(w_vnd.pk),
                "category": str(cat.pk),
                "unit": "month",
                "every": "1",
                "first_on": "2026-01-05",
            },
            "Tên cần có chữ hoặc số, tối đa 200 ký tự.",
        ),
        (
            {
                "name": "Thuê",
                "flow": "expense",
                "wallet": str(w_vnd.pk),
                "category": str(cat.pk),
                "unit": "month",
                "every": "0",
                "first_on": "2026-01-05",
            },
            "Cách mấy kỳ là số từ 1 đến 12.",
        ),
        (
            {
                "name": "Thuê",
                "flow": "expense",
                "wallet": str(w_vnd.pk),
                "category": str(cat.pk),
                "unit": "month",
                "every": "13",
                "first_on": "2026-01-05",
            },
            "Cách mấy kỳ là số từ 1 đến 12.",
        ),
        (
            {
                "name": "Thuê",
                "flow": "expense",
                "wallet": str(w_vnd.pk),
                "category": str(cat.pk),
                "unit": "month",
                "every": "1",
                "first_on": "2026-05-05",
                "last_on": "2026-05-04",
            },
            "Ngày cuối không được trước ngày đầu tiên.",
        ),
        (
            {
                "name": "Chuyển",
                "flow": "transfer",
                "wallet": str(w_vnd.pk),
                "to_wallet": str(w_vnd.pk),
                "unit": "month",
                "every": "1",
                "first_on": "2026-01-05",
            },
            services.InvalidRecurringTransfer.public_message,
        ),
        (
            {
                "name": "Chuyển",
                "flow": "transfer",
                "wallet": str(w_vnd.pk),
                "to_wallet": str(w_usd.pk),
                "unit": "month",
                "every": "1",
                "first_on": "2026-01-05",
            },
            "Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ.",
        ),
    ):
        resp = owner.post(f"{ADMIN_RECURRING}add/", bad_data)
        assert resp.status_code == 200
        assertContains(resp, expected)
    assert Recurring.objects.count() == 0

    # Create a repeat spanning 14 months, settle all 14 days (one deleted entry, rest skipped).
    first = date(2025, 11, 5)
    frozen_clock.current = _at(date(2026, 12, 13))
    repeat = services.create_recurring(
        mode=PUBLIC,
        now=_at(first),
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_vnd.pk,
        category_id=cat.pk,
        amount="4000000",
        unit=RepeatUnit.MONTH,
        every=1,
        first_on=first,
    )
    recorded_turn = services.record_turn(
        repeat.pk, date(2026, 12, 5), mode=PUBLIC, now=_at(date(2026, 12, 5))
    )
    deleted_turn = services.record_turn(
        repeat.pk, date(2026, 11, 5), mode=PUBLIC, now=_at(date(2026, 11, 5))
    )
    assert deleted_turn.entry is not None
    services.delete_ledger_entry(deleted_turn.entry.pk, mode=PUBLIC)
    for m_idx in range(12):
        day = date(2025 + (10 + m_idx) // 12, (10 + m_idx) % 12 + 1, 5)
        services.skip_turn(repeat.pk, day, mode=PUBLIC, now=_at(day))

    # List page shows expected columns and values.
    list_html = owner.get(ADMIN_RECURRING).content.decode()
    for heading in ("Tên", "Loại", "Ví", "Danh mục", "Số tiền", "Lặp lại", "Lần tới", "Ngày cuối"):
        assert heading in list_html
    assert "Tiền nhà" in list_html
    assert "05/01/2027" in list_html

    # Change page shows last 12 days + "Xem tất cả", link to recorded entry, "giao dịch đã xóa".
    # GET of change page and ?turns=all writes nothing.
    change_url = f"{ADMIN_RECURRING}{repeat.pk}/change/"
    changes_before = SyncChange.objects.count()
    change_html = owner.get(change_url).content.decode()
    assert SyncChange.objects.count() == changes_before
    assert "Đã ghi" in change_html
    assert recorded_turn.entry is not None
    assert f"/admin/finance/ledgerentry/{recorded_turn.entry.pk}/change/" in change_html
    assert "giao dịch đã xóa" in change_html
    assert "Bỏ qua" in change_html
    assert ">05/11/2025</td>" not in change_html  # only in the box of the first day
    all_link = _link_with_text(change_html, "Xem tất cả")
    assert "turns=all" in all_link

    # With ?turns=all, GET writes nothing, oldest day (05/11/2025) shows and can be reopened.
    all_html = owner.get(f"{change_url}{all_link}").content.decode()
    assert SyncChange.objects.count() == changes_before
    assert ">05/11/2025</td>" in all_html
    reopen_form = next(f for f in _forms(all_html) if 'value="2025-11-05"' in f and "/reopen/" in f)
    reopened = owner.post(_form_action(reopen_form), _hidden_fields(reopen_form), follow=True)
    assert reopened.status_code == 200
    assert (
        RecurringTurn.objects.get(recurring=repeat, due_on=date(2025, 11, 5)).state
        == TurnState.OPEN
    )

    # Re-sending the same reopen form is stale and writes nothing.
    stale_reopen = owner.post(_form_action(reopen_form), _hidden_fields(reopen_form), follow=True)
    assert services.TurnChangedMeanwhile.public_message in stale_reopen.content.decode()

    # Reopen POST with missing or duplicated fields on a STILL-SETTLED turn with its real token
    # is refused and writes nothing!
    settled_form = next(
        f for f in _forms(all_html) if 'value="2025-12-05"' in f and "/reopen/" in f
    )
    reopen_action = _form_action(settled_form)
    reopen_fields = _hidden_fields(settled_form)
    changes_before_bad_reopen = SyncChange.objects.count()
    for bad_reopen in (
        {"due_on": reopen_fields["due_on"]},
        {
            "due_on": [reopen_fields["due_on"], reopen_fields["due_on"]],
            "pv_state": reopen_fields["pv_state"],
        },
        {
            "due_on": reopen_fields["due_on"],
            "pv_state": [reopen_fields["pv_state"], reopen_fields["pv_state"]],
        },
    ):
        resp = owner.post(reopen_action, bad_reopen, follow=True)
        assert services.TurnChangedMeanwhile.public_message in resp.content.decode()
    assert (
        RecurringTurn.objects.get(recurring=repeat, due_on=date(2025, 12, 5)).state
        == TurnState.SKIPPED
    )
    assert SyncChange.objects.count() == changes_before_bad_reopen

    # Change form validation errors on edit: empty/long name, 0 & 13, last < first, transfers.
    fresh_tok = change_token(owner, change_url)
    edit_base = {
        "name": "Tiền nhà",
        "flow": "expense",
        "wallet": str(w_vnd.pk),
        "amount": "4000000",
        "category": str(cat.pk),
        "to_wallet": "",
        "unit": "month",
        "every": "1",
        "first_on": "2025-11-05",
        "last_on": "",
        **fresh_tok,
    }
    for overrides, expected in (
        ({"name": ""}, "Tên cần có chữ hoặc số, tối đa 200 ký tự."),
        ({"name": "b" * 201}, "Tên cần có chữ hoặc số, tối đa 200 ký tự."),
        ({"every": "0"}, "Cách mấy kỳ là số từ 1 đến 12."),
        ({"every": "13"}, "Cách mấy kỳ là số từ 1 đến 12."),
        ({"last_on": "2025-11-04"}, "Ngày cuối không được trước ngày đầu tiên."),
        (
            {"flow": "transfer", "category": "", "to_wallet": str(w_vnd.pk)},
            services.InvalidRecurringTransfer.public_message,
        ),
        (
            {"flow": "transfer", "category": "", "to_wallet": str(w_usd.pk)},
            "Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ.",
        ),
    ):
        resp = owner.post(change_url, edit_base | overrides)
        assert resp.status_code == 200
        assertContains(resp, expected)
    repeat.refresh_from_db()
    assert repeat.name == "Tiền nhà"

    # Delete confirmation token takes in turns: changing a turn makes delete confirmation stale!
    del_url = f"{ADMIN_RECURRING}{repeat.pk}/delete/"
    tok = delete_token(owner, del_url)
    services.skip_turn(repeat.pk, date(2025, 11, 5), mode=PUBLIC, now=_at(date(2026, 12, 13)))
    stale_del = owner.post(del_url, {"post": "yes", **tok}, follow=True)
    assert stale_del.status_code == 200
    assert STALE_DELETE_MESSAGE in stale_del.content.decode()
    assert Recurring.objects.filter(pk=repeat.pk).exists()

    # Stale change form protection on RecurringAdmin.
    chg_tok = change_token(owner, change_url)
    services.update_recurring(
        repeat.pk, mode=PUBLIC, now=_at(date(2026, 12, 13)), changes={"name": "Tiền nhà mới"}
    )
    stale_chg = owner.post(
        change_url,
        {
            "name": "Ghi đè cũ",
            "flow": "expense",
            "wallet": str(w_vnd.pk),
            "amount": "4000000",
            "category": str(cat.pk),
            "to_wallet": "",
            "unit": "month",
            "every": "1",
            "first_on": "2025-11-05",
            "last_on": "",
            **chg_tok,
        },
    )
    assert stale_chg.status_code == 200
    assert STALE_FORM_MESSAGE in stale_chg.content.decode()
    assert Recurring.objects.get(pk=repeat.pk).name == "Tiền nhà mới"

    # Category delete confirmation page lists repeats protecting the category (including
    # a repeat whose wallet is in the trash, as received via sync).
    cat_only_repeat = make_category("Chỉ lặp", flow=CategoryFlow.EXPENSE)
    w_trash = make_wallet("Ví rác", opened_on=START)
    vault.trash_entry(w_trash.pk, mode=PUBLIC, now=_at(date(2026, 12, 13)))
    receive_recurring(
        name="Lặp ví rác",
        wallet=w_trash,
        category=cat_only_repeat,
        amount=100_000,
        first_on=date(2026, 12, 13),
    )
    cat_del_html = owner.get(
        f"/admin/finance/category/{cat_only_repeat.pk}/delete/"
    ).content.decode()
    assert services.CategoryInRepeat.public_message in cat_del_html

    # LedgerSourceFilter "nguồn": separates manual vs repeat transactions.
    manual = book(w_vnd, cat, "99000", occurred_on=date(2026, 12, 1))
    services.update_ledger_entry(
        manual.pk, mode=PUBLIC, now=_at(date(2026, 12, 13)), changes={"note": "Tự nhập mẫu"}
    )
    ledger_manual = owner.get(f"{ADMIN_LEDGER}?source=manual").content.decode()
    assert "Tự nhập mẫu" in ledger_manual
    assert "Tiền nhà" not in ledger_manual
    ledger_repeat = owner.get(f"{ADMIN_LEDGER}?source=repeat").content.decode()
    assert "Tiền nhà" in ledger_repeat
    assert "Tự nhập mẫu" not in ledger_repeat


def test_recurring_admin_change_form_flow_currency_clear_amount_and_noop(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    vnd, usd = currency_id("VND"), currency_id("USD")
    w1 = make_wallet("Ngân hàng A", opened_on=START, currency_id=vnd)
    w2 = make_wallet("Ví B", opened_on=START, currency_id=vnd)
    w_usd = make_wallet("Ví USD", opened_on=START, currency_id=usd)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    frozen_clock.current = _at(JAN_5)

    repeat = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Chuyển định kỳ",
        flow=LedgerFlow.TRANSFER,
        wallet_id=w1.pk,
        to_wallet_id=w2.pk,
        amount="2000000",
        first_on=JAN_5,
    )
    change_url = f"{ADMIN_RECURRING}{repeat.pk}/change/"

    # Transfer -> Expense saved through the admin form.
    tok = change_token(owner, change_url)
    to_exp = owner.post(
        change_url,
        {
            "name": "Chuyển định kỳ",
            "flow": "expense",
            "wallet": str(w1.pk),
            "amount": "2000000",
            "category": str(cat.pk),
            "to_wallet": "",
            "unit": "month",
            "every": "1",
            "first_on": "2027-01-05",
            "last_on": "",
            **tok,
        },
        follow=True,
    )
    assert to_exp.status_code == 200
    repeat.refresh_from_db()
    assert (repeat.flow, repeat.category_id, repeat.to_wallet_id) == (
        LedgerFlow.EXPENSE,
        cat.pk,
        None,
    )

    # Expense -> Transfer back through the admin form.
    tok2 = change_token(owner, change_url)
    to_trf = owner.post(
        change_url,
        {
            "name": "Chuyển định kỳ",
            "flow": "transfer",
            "wallet": str(w1.pk),
            "amount": "2000000",
            "category": "",
            "to_wallet": str(w2.pk),
            "unit": "month",
            "every": "1",
            "first_on": "2027-01-05",
            "last_on": "",
            **tok2,
        },
        follow=True,
    )
    assert to_trf.status_code == 200
    repeat.refresh_from_db()
    assert (repeat.flow, repeat.category_id, repeat.to_wallet_id) == (
        LedgerFlow.TRANSFER,
        None,
        w2.pk,
    )

    # Switch to an expense on a wallet of another currency (USD) with a new amount.
    tok3 = change_token(owner, change_url)
    to_usd = owner.post(
        change_url,
        {
            "name": "Chuyển định kỳ",
            "flow": "expense",
            "wallet": str(w_usd.pk),
            "amount": "12.50",
            "category": str(cat.pk),
            "to_wallet": "",
            "unit": "month",
            "every": "1",
            "first_on": "2027-01-05",
            "last_on": "",
            **tok3,
        },
        follow=True,
    )
    assert to_usd.status_code == 200
    repeat.refresh_from_db()
    assert (repeat.wallet_id, repeat.amount) == (w_usd.pk, 1250)

    # Clear the amount through the admin form.
    tok4 = change_token(owner, change_url)
    cleared = owner.post(
        change_url,
        {
            "name": "Chuyển định kỳ",
            "flow": "expense",
            "wallet": str(w_usd.pk),
            "amount": "",
            "category": str(cat.pk),
            "to_wallet": "",
            "unit": "month",
            "every": "1",
            "first_on": "2027-01-05",
            "last_on": "",
            **tok4,
        },
        follow=True,
    )
    assert cleared.status_code == 200
    repeat.refresh_from_db()
    assert repeat.amount is None

    # A save that changes nothing writes nothing!
    rev_before = repeat.rev
    changes_before = SyncChange.objects.count()
    tok5 = change_token(owner, change_url)
    noop = owner.post(
        change_url,
        {
            "name": "Chuyển định kỳ",
            "flow": "expense",
            "wallet": str(w_usd.pk),
            "amount": "",
            "category": str(cat.pk),
            "to_wallet": "",
            "unit": "month",
            "every": "1",
            "first_on": "2027-01-05",
            "last_on": "",
            **tok5,
        },
        follow=True,
    )
    assert noop.status_code == 200
    repeat.refresh_from_db()
    assert repeat.rev == rev_before
    assert SyncChange.objects.count() == changes_before


def test_review_page_closed_wallet_and_before_wallet_start_refuse_record_and_allow_skip(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    w_closed = make_wallet("Ví đóng", opened_on=START)
    w_late = make_wallet("Ví mới mở", opened_on=date(2027, 1, 10), now=_at(date(2027, 1, 12)))
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)

    # Repeat 1: due on Jan 5, then wallet closed.
    r_closed = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Khoản ví đóng",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_closed.pk,
        category_id=cat.pk,
        amount="300000",
        first_on=JAN_5,
    )
    services.update_wallet(w_closed.pk, mode=PUBLIC, now=_at(JAN_5), changes={"closed": True})

    # Repeat 2: due on Jan 5, before w_late.opened_on (Jan 10).
    r_early = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Khoản trước ngày ví",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_late.pk,
        category_id=cat.pk,
        amount="200000",
        first_on=JAN_5,
    )
    frozen_clock.current = _at(date(2027, 1, 12))

    # 1. "Ghi" on closed wallet -> row shows RecurringWalletClosed, writes nothing, "Bỏ qua" works.
    html = owner.get(ADMIN_REVIEW).content.decode()
    closed_form = next(f for f in _forms(html) if str(r_closed.pk) in f and 'value="record"' in f)
    changes_before = SyncChange.objects.count()
    refused_closed = owner.post(
        ADMIN_REVIEW,
        {**_hidden_fields(closed_form), "amount": "300000", "action": "record"},
    )
    assert refused_closed.status_code == 200
    assert services.RecurringWalletClosed.public_message in refused_closed.content.decode()
    assert LedgerEntry.objects.count() == 0
    assert RecurringTurn.objects.count() == 0
    assert SyncChange.objects.count() == changes_before

    skipped_closed = owner.post(
        ADMIN_REVIEW, {**_hidden_fields(closed_form), "action": "skip"}, follow=True
    )
    assert "Đã bỏ qua lần này." in skipped_closed.content.decode()
    assert RecurringTurn.objects.get(recurring=r_closed, due_on=JAN_5).state == TurnState.SKIPPED

    # 2. "Ghi" on day before wallet start -> row shows LedgerBeforeWalletStart, writes nothing,
    #    and "Bỏ qua" still works!
    html2 = owner.get(ADMIN_REVIEW).content.decode()
    early_form = next(f for f in _forms(html2) if str(r_early.pk) in f and 'value="record"' in f)
    changes_before2 = SyncChange.objects.count()
    refused_early = owner.post(
        ADMIN_REVIEW,
        {**_hidden_fields(early_form), "amount": "200000", "action": "record"},
    )
    assert refused_early.status_code == 200
    assert services.LedgerBeforeWalletStart.public_message in refused_early.content.decode()
    assert LedgerEntry.objects.count() == 0
    assert SyncChange.objects.count() == changes_before2

    skipped_early = owner.post(
        ADMIN_REVIEW, {**_hidden_fields(early_form), "action": "skip"}, follow=True
    )
    assert "Đã bỏ qua lần này." in skipped_early.content.decode()
    assert RecurringTurn.objects.get(recurring=r_early, due_on=JAN_5).state == TurnState.SKIPPED


def test_edit_then_record_closed_wallet_leaves_wallet_and_amount_empty_with_one_open_wallet(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    vnd, usd = currency_id("VND"), currency_id("USD")
    w_closed_vnd = make_wallet("Ví VND đã đóng", opened_on=START, currency_id=vnd)
    w_only_open_usd = make_wallet("Ví USD duy nhất", opened_on=START, currency_id=usd)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)

    frozen_clock.current = _at(JAN_5)
    repeat = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_closed_vnd.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )
    services.update_wallet(w_closed_vnd.pk, mode=PUBLIC, now=_at(JAN_5), changes={"closed": True})

    edit_url = _link_with_text(owner.get(ADMIN_REVIEW).content.decode(), "Sửa rồi ghi")
    add_resp = owner.get(edit_url)
    assert add_resp.status_code == 200
    form = add_resp.context["adminform"].form
    assert not form["wallet"].value()
    assert not form["amount"].value()
    assert f'value="{w_only_open_usd.pk}" selected' not in add_resp.content.decode()
    assert form["note"].value() == "Tiền nhà"
    assert str(form["occurred_on"].value()) == "2027-01-05"

    # Transfer whose receiving wallet is closed: source wallet & amount stay filled, to_wallet
    # stays empty (nothing picked automatically).
    w_open_vnd = make_wallet("Ví VND mở", opened_on=START, currency_id=vnd)
    w_closed_dest = make_wallet("Ví nhận đã đóng", opened_on=START, currency_id=vnd)
    trf = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Chuyển tiết kiệm",
        flow=LedgerFlow.TRANSFER,
        wallet_id=w_open_vnd.pk,
        to_wallet_id=w_closed_dest.pk,
        amount="1000000",
        first_on=JAN_5,
    )
    services.update_wallet(w_closed_dest.pk, mode=PUBLIC, now=_at(JAN_5), changes={"closed": True})
    review_html = owner.get(ADMIN_REVIEW).content.decode()
    trf_form = next(f for f in _forms(review_html) if str(trf.pk) in f and 'value="record"' in f)
    trf_edit_url = _link_with_text(trf_form, "Sửa rồi ghi")
    trf_add = owner.get(trf_edit_url)
    assert trf_add.status_code == 200
    trf_add_form = trf_add.context["adminform"].form
    assert str(trf_add_form["wallet"].value()) == str(w_open_vnd.pk)
    assert trf_add_form["amount"].value() == "1000000"
    assert not trf_add_form["to_wallet"].value()
    assert str(repeat.pk) in review_html


def test_wallet_delete_refused_in_api_and_admin_when_wallet_has_repeats(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    frozen_clock.current = _at(JAN_5)
    wallets_url = "/admin/finance/wallet/"
    empty = make_wallet("Ví trống", opened_on=START)
    used = make_wallet("Ví có lặp", opened_on=START)
    other = make_wallet("Ví thay thế", opened_on=START)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)
    repeat = services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=used.pk,
        category_id=cat.pk,
        amount="4000000",
        first_on=JAN_5,
    )

    # API refuses trashing a wallet used by a repeat with exact WalletHasRepeats text.
    refused = owner.post(f"/api/entries/{used.pk}/trash")
    assert refused.status_code == 400
    assert refused.json() == {"detail": services.WalletHasRepeats.public_message}
    assert Wallet.objects.get(pk=used.pk).deleted_at is None

    # API refuses purging a trashed wallet that received a peer repeat.
    trashed = make_wallet("Ví thùng rác", opened_on=START)
    vault.trash_entry(trashed.pk, mode=PUBLIC, now=_at(JAN_5))
    receive_recurring(name="Lặp từ máy kia", wallet=trashed, category=cat, first_on=JAN_5)
    purge_refused = owner.delete(f"/api/trash/{trashed.pk}")
    assert purge_refused.status_code == 400
    assert purge_refused.json() == {"detail": services.WalletHasRepeats.public_message}
    assert Wallet.objects.filter(pk=trashed.pk).exists()

    # Single admin delete shows WalletHasRepeats + link to repeats list, deletes nothing.
    single_url = f"{wallets_url}{used.pk}/delete/"
    expected_html = escape(services.WalletHasRepeats.public_message)
    for response in (owner.get(single_url), owner.post(single_url, {"post": "yes"})):
        assert response.status_code == 200
        html = response.content.decode()
        assert expected_html in html
        assert f'href="{ADMIN_RECURRING}"' in html
    assert Wallet.objects.get(pk=used.pk).deleted_at is None

    # Bulk admin delete of [empty, used] shows WalletHasRepeats + link, deletes NEITHER.
    bulk = {
        "action": "delete_selected",
        ACTION_CHECKBOX_NAME: [str(empty.pk), str(used.pk)],
    }
    for payload in (bulk, bulk | {"post": "yes"}):
        response = owner.post(wallets_url, payload)
        assert response.status_code == 200
        html = response.content.decode()
        assert expected_html in html
        assert f'href="{ADMIN_RECURRING}"' in html
    assert Wallet.objects.get(pk=empty.pk).deleted_at is None
    assert Wallet.objects.get(pk=used.pk).deleted_at is None

    # When BOTH an entry and a repeat name the wallet, WalletHasEntries wins in API & admin.
    entry = services.create_ledger_entry(
        mode=PUBLIC,
        now=_at(JAN_5),
        flow=LedgerFlow.EXPENSE,
        wallet_id=used.pk,
        category_id=cat.pk,
        amount="50000",
        occurred_on=JAN_5,
        note="Một giao dịch",
    )
    both_api = owner.post(f"/api/entries/{used.pk}/trash")
    assert both_api.status_code == 400
    assert both_api.json() == {"detail": services.WalletHasEntries.public_message}
    both_admin = owner.get(single_url).content.decode()
    assert escape(services.WalletHasEntries.public_message) in both_admin
    assert f"{ADMIN_LEDGER}?wallet={used.pk}" in both_admin

    # Removing the entry and moving the repeat away frees `used` so API trash succeeds!
    services.delete_ledger_entry(entry.pk, mode=PUBLIC)
    services.update_recurring(repeat.pk, mode=PUBLIC, now=_at(JAN_5), changes={"wallet": other.pk})
    ok = owner.post(f"/api/entries/{used.pk}/trash")
    assert ok.status_code == 200
    assert Wallet.objects.get(pk=used.pk).deleted_at is not None


def test_review_and_reopen_permissions_and_methods(owner: Client) -> None:
    w = make_wallet("Ví A", opened_on=START)
    cat = make_category("Chi", flow=CategoryFlow.EXPENSE)
    repeat = services.create_recurring(
        mode=PUBLIC,
        now=NOW,
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w.pk,
        category_id=cat.pk,
        amount="100000",
        first_on=date(2026, 12, 13),
    )
    reopen_url = f"{ADMIN_RECURRING}{repeat.pk}/reopen/"

    assert owner.put(ADMIN_REVIEW).status_code == 405
    assert owner.delete(ADMIN_REVIEW).status_code == 405
    assert owner.get(reopen_url).status_code == 405
    assert Client().get(ADMIN_REVIEW).status_code == 302

    user = get_user_model().objects.get()
    user.is_superuser = False
    user.save(update_fields=["is_superuser"])
    assert owner.get(ADMIN_REVIEW).status_code == 403
    assert owner.post(ADMIN_REVIEW, {}).status_code == 403
    assert owner.post(reopen_url, {}).status_code == 403
    assert "khoản cần xem lại" not in owner.get("/admin/").content.decode()

    view_ledger = Permission.objects.get(
        codename="view_ledgerentry", content_type__app_label="finance"
    )
    user.user_permissions.add(view_ledger)
    view_resp = owner.get(ADMIN_REVIEW)
    assert view_resp.status_code == 200
    assert 'value="record"' not in view_resp.content.decode()
    assert owner.post(ADMIN_REVIEW, {}).status_code == 403
    assert "1 khoản cần xem lại." in owner.get("/admin/").content.decode()

    # With change_ledgerentry ONLY (no add_ledgerentry): "Ghi" & "Sửa rồi ghi" hidden,
    # POST record is 403, while POST skip still works!
    change_ledger = Permission.objects.get(
        codename="change_ledgerentry", content_type__app_label="finance"
    )
    user.user_permissions.add(change_ledger)
    change_only_html = owner.get(ADMIN_REVIEW).content.decode()
    assert 'value="record"' not in change_only_html
    assert "Sửa rồi ghi" not in change_only_html
    assert 'value="skip"' in change_only_html
    skip_form = _review_row_form(change_only_html, button_value="skip")
    assert (
        owner.post(
            ADMIN_REVIEW,
            {**_hidden_fields(skip_form), "amount": "100000", "action": "record"},
        ).status_code
        == 403
    )
    assert LedgerEntry.objects.count() == 0
    skipped = owner.post(ADMIN_REVIEW, {**_hidden_fields(skip_form), "action": "skip"}, follow=True)
    assert skipped.status_code == 200
    assert RecurringTurn.objects.get(recurring=repeat).state == TurnState.SKIPPED


# --- API contract, validation, tokens, and status codes ------------------------------------


def test_recurring_and_review_api_shape_validation_and_turn_actions(
    owner: Client, frozen_clock: _FakeClock
) -> None:
    vnd, usd = currency_id("VND"), currency_id("USD")
    w1 = make_wallet("Ngân hàng A", opened_on=START, currency_id=vnd)
    w2 = make_wallet("Ví B", opened_on=START, currency_id=vnd)
    w_usd = make_wallet("Ví USD", opened_on=START, currency_id=usd)
    cat = make_category("Nhà ở", flow=CategoryFlow.EXPENSE)

    frozen_clock.current = _at(JAN_5)

    # Validation errors on POST /api/recurring (400 with exact spec texts).
    base_payload: dict[str, Any] = {
        "name": "Tiền nhà",
        "flow": "expense",
        "wallet": str(w1.pk),
        "category": str(cat.pk),
        "amount": "4000000",
        "unit": "month",
        "every": 1,
        "first_on": "2027-01-05",
    }
    for overrides, expected in (
        ({"name": ""}, "Tên cần có chữ hoặc số, tối đa 200 ký tự."),
        ({"name": "x" * 201}, "Tên cần có chữ hoặc số, tối đa 200 ký tự."),
        ({"every": 0}, "Cách mấy kỳ là số từ 1 đến 12."),
        ({"every": 13}, "Cách mấy kỳ là số từ 1 đến 12."),
        ({"last_on": "2027-01-04"}, "Ngày cuối không được trước ngày đầu tiên."),
        (
            {"flow": "transfer", "category": None, "to_wallet": str(w1.pk)},
            services.InvalidRecurringTransfer.public_message,
        ),
        (
            {"flow": "transfer", "category": None, "to_wallet": str(w_usd.pk)},
            "Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ.",
        ),
    ):
        resp = owner.post(API_RECURRING, json.dumps(base_payload | overrides), content_type=JSON)
        assert resp.status_code == 400
        assert resp.json()["detail"] == expected
    assert Recurring.objects.count() == 0

    # Create, list, get, patch.
    created = owner.post(API_RECURRING, json.dumps(base_payload), content_type=JSON)
    assert created.status_code == 201, created.content
    rec = created.json()
    rec_id = rec["id"]
    assert rec["name"] == "Tiền nhà"
    assert rec["amount"] == "4000000"
    assert rec["currency"] == "VND"
    assert rec["next_due"] == "2027-01-05"

    listed = owner.get(API_RECURRING)
    assert listed.status_code == 200
    assert [row["id"] for row in listed.json()] == [rec_id]

    patched = owner.patch(
        f"{API_RECURRING}/{rec_id}",
        json.dumps({"amount": "4200000"}),
        content_type=JSON,
    )
    assert patched.status_code == 200
    assert patched.json()["amount"] == "4200000"

    # Patch validation errors: every invalid field refused with spec text, nothing written.
    rev_before_bad_patch = Recurring.objects.get(pk=rec_id).rev
    changes_before_bad_patch = SyncChange.objects.count()
    for bad_fields, expected in (
        ({"name": ""}, "Tên cần có chữ hoặc số, tối đa 200 ký tự."),
        ({"name": "x" * 201}, "Tên cần có chữ hoặc số, tối đa 200 ký tự."),
        ({"every": 0}, "Cách mấy kỳ là số từ 1 đến 12."),
        ({"every": 13}, "Cách mấy kỳ là số từ 1 đến 12."),
        ({"last_on": "2027-01-04"}, "Ngày cuối không được trước ngày đầu tiên."),
        (
            {"flow": "transfer", "category": None, "to_wallet": str(w1.pk)},
            services.InvalidRecurringTransfer.public_message,
        ),
        (
            {"flow": "transfer", "category": None, "to_wallet": str(w_usd.pk)},
            "Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ.",
        ),
    ):
        bad_patch = owner.patch(
            f"{API_RECURRING}/{rec_id}", json.dumps(bad_fields), content_type=JSON
        )
        assert bad_patch.status_code == 400
        assert bad_patch.json()["detail"] == expected
    assert Recurring.objects.get(pk=rec_id).rev == rev_before_bad_patch
    assert SyncChange.objects.count() == changes_before_bad_patch

    # Also add a coming repeat (+3 days) so coming is populated.
    services.create_recurring(
        mode=PUBLIC,
        now=_at(JAN_5),
        name="Sắp tới",
        flow=LedgerFlow.TRANSFER,
        wallet_id=w1.pk,
        to_wallet_id=w2.pk,
        amount="500000",
        first_on=date(2027, 1, 8),
    )

    # GET /api/ledger/review (fixed path before /{entry_id}) returns exact ReviewOut shape.
    review = owner.get(API_REVIEW)
    assert review.status_code == 200
    payload = review.json()
    assert set(payload) == {"repeats", "total", "coming"}
    assert payload["total"] == 1
    assert len(payload["repeats"]) == 1
    row = payload["repeats"][0]
    assert set(row) == {
        "recurring_id",
        "due_on",
        "name",
        "flow",
        "wallet",
        "to_wallet",
        "category",
        "amount",
        "look_alike",
        "state",
    }
    assert row["recurring_id"] == rec_id
    assert row["due_on"] == "2027-01-05"
    assert row["amount"] == "4200000"
    assert row["look_alike"] is None
    assert len(payload["coming"]) == 1
    assert payload["coming"][0]["due_on"] == "2027-01-08"

    turn_url = f"{API_RECURRING}/{rec_id}/turns/2027-01-05"
    state = row["state"]

    # 422 rules: missing state, bad action, amount outside record, entry outside/missing on take.
    for invalid_body in (
        {"action": "skip"},
        {"action": "bogus", "state": state},
        {"action": "skip", "state": state, "amount": "100"},
        {"action": "skip", "state": state, "entry": str(new_id())},
        {"action": "record", "state": state, "entry": str(new_id())},
        {"action": "take", "state": state},
        {"action": "take", "state": state, "entry": str(new_id()), "amount": "100"},
        {"action": "reopen", "state": state, "amount": "100"},
        {"action": "reopen", "state": state, "entry": str(new_id())},
        {"action": "skip", "state": state, "extra": 1},
    ):
        assert owner.post(turn_url, json.dumps(invalid_body), content_type=JSON).status_code == 422

    # Wrong state -> 400 "Settled or changed meanwhile".
    wrong_state = owner.post(
        turn_url, json.dumps({"action": "record", "state": "wrong"}), content_type=JSON
    )
    assert wrong_state.status_code == 400
    assert wrong_state.json()["detail"] == services.TurnChangedMeanwhile.public_message

    # Record via API -> 200, entry has source="repeat".
    rec_resp = owner.post(
        turn_url, json.dumps({"action": "record", "state": state}), content_type=JSON
    )
    assert rec_resp.status_code == 200, rec_resp.content
    rec_body = rec_resp.json()
    assert rec_body["decision"] == "recorded"
    assert rec_body["entry"]["source"] == "repeat"
    assert rec_body["entry"]["amount"] == "4200000"

    # Reopen via API using state from GET /api/recurring/{id}.
    detail = owner.get(f"{API_RECURRING}/{rec_id}").json()
    assert len(detail["turns"]) == 1
    reopen_resp = owner.post(
        turn_url,
        json.dumps({"action": "reopen", "state": detail["turns"][0]["state"]}),
        content_type=JSON,
    )
    assert reopen_resp.status_code == 200
    assert reopen_resp.json()["decision"] == "open"

    # Now the entry from before is offered as look_alike; taking a DIFFERENT matching entry with
    # this state is refused (400 SuggestedEntryChanged), then taking the suggested entry works!
    other_matching = services.create_ledger_entry(
        mode=PUBLIC,
        now=_at(JAN_5),
        flow=LedgerFlow.EXPENSE,
        wallet_id=w1.pk,
        category_id=cat.pk,
        amount="4200000",
        occurred_on=date(2027, 1, 4),
        note="Giao dịch khác",
    )
    review2 = owner.get(API_REVIEW).json()
    row2 = review2["repeats"][0]
    assert row2["look_alike"]["id"] == rec_body["entry"]["id"]
    wrong_take = owner.post(
        turn_url,
        json.dumps({"action": "take", "state": row2["state"], "entry": str(other_matching.pk)}),
        content_type=JSON,
    )
    assert wrong_take.status_code == 400
    assert wrong_take.json()["detail"] == services.SuggestedEntryChanged.public_message
    take_resp = owner.post(
        turn_url,
        json.dumps({"action": "take", "state": row2["state"], "entry": row2["look_alike"]["id"]}),
        content_type=JSON,
    )
    assert take_resp.status_code == 200
    assert take_resp.json()["decision"] == "recorded"

    # Reopen and skip via API.
    detail2 = owner.get(f"{API_RECURRING}/{rec_id}").json()
    reopen2 = owner.post(
        turn_url,
        json.dumps({"action": "reopen", "state": detail2["turns"][0]["state"]}),
        content_type=JSON,
    )
    assert reopen2.status_code == 200
    review3 = owner.get(API_REVIEW).json()
    skip_resp = owner.post(
        turn_url,
        json.dumps({"action": "skip", "state": review3["repeats"][0]["state"]}),
        content_type=JSON,
    )
    assert skip_resp.status_code == 200
    assert skip_resp.json()["decision"] == "skipped"

    # Manual ledger API cannot set source.
    manual_resp = owner.post(
        API_LEDGER,
        json.dumps(
            {
                "flow": "expense",
                "wallet": str(w1.pk),
                "category": str(cat.pk),
                "amount": "10000",
                "source": "repeat",
            }
        ),
        content_type=JSON,
    )
    assert manual_resp.status_code == 201
    assert manual_resp.json()["source"] == "manual"
    assert (
        owner.patch(
            f"{API_LEDGER}/{manual_resp.json()['id']}",
            json.dumps({"source": "repeat"}),
            content_type=JSON,
        ).status_code
        == 422
    )

    # Delete repeat via API -> 204, then 404.
    assert owner.delete(f"{API_RECURRING}/{rec_id}").status_code == 204
    assert owner.get(f"{API_RECURRING}/{rec_id}").status_code == 404
    assert owner.delete(f"{API_RECURRING}/{rec_id}").status_code == 404

    # Same results with PIN unlocked (finance is never NSFW).
    unlock(owner)
    assert owner.get(API_REVIEW).status_code == 200
