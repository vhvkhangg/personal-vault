"""HTTP admin and export tests for wallet checks (docs/modules/finance.md → Wallet checks)."""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta
from html import escape
from typing import Any
from uuid import UUID

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.db import connection
from django.test import Client
from django.test.utils import CaptureQueriesContext
from pytest_django.asserts import assertContains

from apps.finance import duplicates, exports, services
from apps.finance.models import CategoryFlow, LedgerEntry, LedgerFlow, WalletCheck, WalletType
from apps.finance.tests.factories import (
    MARK,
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
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id
from tests.helpers import FakeClock, change_token, delete_token, make_owner_client

pytestmark = pytest.mark.django_db
ADMIN_WALLETS = "/admin/finance/wallet/"
ADMIN_LEDGER = "/admin/finance/ledgerentry/"
ADMIN_DUPLICATES = f"{ADMIN_LEDGER}duplicates/"
START = date(2026, 1, 1)
# 25/12/2026 12:00 Vietnam time (UTC+7).
DEC_25_NOON = datetime(2026, 12, 25, 5, 0, tzinfo=UTC)
DEC_31_NOON = datetime(2026, 12, 31, 5, 0, tzinfo=UTC)
JAN_05_NOON = datetime(2027, 1, 5, 5, 0, tzinfo=UTC)

SYNC_NOTE = "Dùng hai máy thì đồng bộ cả hai trước: máy kia có thể còn giao dịch chưa gửi."
SIGN_NOTE = (
    "Số vừa nhập đúng bằng số dư trong app nhưng ngược dấu. "
    "Thẻ tín dụng hay khoản nợ thì nhập số âm: xóa lần này rồi nhập lại."
)
ENTERED_AFTER_NOTE = (
    "Có giao dịch cùng ngày được ghi sau lần đối chiếu này nên số lệch có thể không còn đúng. "
    "Xem lại số dư thực tế rồi đối chiếu lại."
)
BEFORE_START_TEXT = "Ngày này trước ngày bắt đầu của ví nên không so được."
NO_ENTRIES_TEXT = "Không có giao dịch nào trong khoảng này."
NO_CHECK_TEXT = "Chưa đối chiếu lần nào."
DELETED_TEXT = "Đã xóa lần đối chiếu."
LATER_ENTRIES_HEADING = "Giao dịch cùng ngày ghi sau lúc khớp"
ALREADY_MATCHED_TEXT = (
    "Lần đối chiếu này đã khớp nên chưa ghi gì: có thể khoản này vừa được ghi hoặc đồng bộ về. "
    "Vẫn muốn ghi thì vào Giao dịch → Thêm."
)
DIFFERENCE_CHANGED_TEXT = (
    "Số lệch đã thay đổi sau khi trang này mở ra nên chưa ghi gì: "
    "có thể khoản này vừa được ghi hoặc đồng bộ về. "
    "Mở lại lần đối chiếu để xem số lệch mới."
)
CHECK_DELETED_TEXT = (
    "Lần đối chiếu này đã bị xóa sau khi trang này mở ra nên chưa ghi gì. "
    "Vẫn muốn ghi thì vào Giao dịch → Thêm."
)
HINT_EXTRA = "Bỏ giao dịch này thì khớp: có thể ghi thừa, nhầm ví, hoặc ngân hàng chưa tính."
HINT_WRONG_WAY = "Đổi chiều giao dịch này (Chi thành Thu, hoặc ngược lại) thì khớp."
HINT_WRONG_WAY_TRANSFER = (
    "Đổi chiều giao dịch này (đổi chỗ hai ví, và hai số tiền nếu khác tiền tệ) thì khớp."
)
HINT_OTHER_WALLET = "Đang ghi ở ví khác: chuyển sang ví này thì khớp."
DATE_HELP = "Ngày bạn xem số dư. Không sau hôm nay."
BALANCE_HELP = (
    "Số ngân hàng đang hiện, hoặc tiền mặt đếm được, ví dụ 1500000 (VND), 12.34 (USD). "
    "Thẻ tín dụng hay khoản nợ: số âm, ví dụ -2000000 khi còn nợ 2 triệu. "
    "Không dùng dấu ngăn hàng nghìn."
)


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock(DEC_25_NOON)
    monkeypatch.setattr(vault, "clock", fake)
    return fake


@pytest.fixture
def owner(clock: FakeClock) -> Client:
    return make_owner_client()


def _checks_url(wallet_id: UUID) -> str:
    return f"{ADMIN_WALLETS}{wallet_id}/checks/"


def _check_url(wallet_id: UUID, check_id: UUID) -> str:
    return f"{ADMIN_WALLETS}{wallet_id}/checks/{check_id}/"


def _make_raw_check(wallet: Any, *, checked_on: date, balance: int, check_id: UUID) -> WalletCheck:
    return WalletCheck.objects.create(
        id=check_id, wallet=wallet, checked_on=checked_on, balance=balance
    )


def _make_later_day_check(
    wallet: Any, *, checked_on: date, balance: int, seq: int = 1
) -> WalletCheck:
    """Create a check with a deterministic UUIDv7 on the day after `checked_on` (closing check)."""
    later = datetime(
        checked_on.year, checked_on.month, checked_on.day, 5, 0, tzinfo=UTC
    ) + timedelta(days=1)
    return _make_raw_check(
        wallet, checked_on=checked_on, balance=balance, check_id=uuid7_at(later, seq)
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
    note: str = MARK,
) -> LedgerEntry:
    return LedgerEntry.objects.create(
        id=entry_id,
        flow=flow,
        wallet=wallet,
        amount=amount,
        category=category,
        to_wallet=to_wallet,
        to_amount=to_amount,
        occurred_on=occurred_on,
        note=note,
    )


def _hrefs(html: str) -> list[str]:
    return re.findall(r'href="([^"]+)"', html)


def _theads(html: str) -> list[str]:
    return re.findall(r"<thead>(.*?)</thead>", html, re.DOTALL)


def _head_cells(thead: str) -> list[str]:
    return re.findall(r"<th[^>]*>(.*?)</th>", thead, re.DOTALL)


def _tbodies(html: str) -> list[str]:
    return re.findall(r"<tbody>(.*?)</tbody>", html, re.DOTALL)


def _row_cells(tbody: str) -> list[list[str]]:
    rows = re.findall(r"<tr>(.*?)</tr>", tbody, re.DOTALL)
    return [re.findall(r"<td[^>]*>(.*?)</td>", row, re.DOTALL) for row in rows]


def _style_props(tag_html: str) -> dict[str, str]:
    match = re.search(r'style="([^"]*)"', tag_html)
    if match is None:
        return {}
    props: dict[str, str] = {}
    for item in match.group(1).split(";"):
        part = item.strip()
        if ":" in part:
            key, value = part.split(":", 1)
            props[key.strip().lower()] = value.strip()
    return props


def _difference_field(html: str) -> dict[str, str]:
    match = re.search(
        r'<input[^>]*name="pv_difference"[^>]*value="([^"]*)"',
        html,
    )
    if match is None:
        match = re.search(
            r'<input[^>]*value="([^"]*)"[^>]*name="pv_difference"',
            html,
        )
    assert match is not None, "hidden pv_difference field not found"
    return {"pv_difference": match.group(1)}


def _has_difference_field(html: str) -> bool:
    return 'name="pv_difference"' in html


# --- Walk-throughs 1 to 7 --------------------------------------------------------------------


def test_walkthrough_1_matched_check_and_wallet_list_and_change_link(
    owner: Client, clock: FakeClock
) -> None:
    bank = make_wallet(
        "Ngân hàng A",
        wallet_type=WalletType.BANK,
        opened_on=START,
        opening_balance="18300000",
    )

    list_before = owner.get(ADMIN_WALLETS).content.decode()
    assert f'<a href="{_checks_url(bank.pk)}">Đối chiếu</a>' in list_before
    assert list_before.index("Số dư") < list_before.index("Đối chiếu")
    change_before = owner.get(f"{ADMIN_WALLETS}{bank.pk}/change/").content.decode()
    assert f'<a href="{_checks_url(bank.pk)}">Đối chiếu</a>' in change_before

    page_empty = owner.get(_checks_url(bank.pk))
    assert page_empty.status_code == 200
    html_empty = page_empty.content.decode()
    for expected in (
        "Đối chiếu ví",
        f"Ngân hàng A {MARK}",
        "18 300 000 VND",
        'value="2026-12-25"',
        'autocomplete="off"',
        DATE_HELP,
        BALANCE_HELP,
        NO_CHECK_TEXT,
        f'<a href="{ADMIN_WALLETS}{bank.pk}/change/">Ngân hàng A {MARK}</a>',
    ):
        assert expected in html_empty
    # Wallet name must never leak into <title>.
    title_match = re.search(r"<title>(.*?)</title>", html_empty, re.DOTALL)
    assert title_match is not None
    assert f"Ngân hàng A {MARK}" not in title_match.group(1)
    assert "Khớp." not in html_empty
    assert SYNC_NOTE not in html_empty
    assert NO_ENTRIES_TEXT not in html_empty
    assert "Ghi khoản còn thiếu" not in html_empty

    created = owner.post(_checks_url(bank.pk), {"checked_on": "2026-12-25", "balance": "18300000"})
    check = WalletCheck.objects.get(wallet=bank)
    assert created.status_code == 302
    assert created["Location"] == _check_url(bank.pk, check.pk)

    detail_page = owner.get(_check_url(bank.pk, check.pk))
    assert detail_page.status_code == 200
    html = detail_page.content.decode()
    assert "Khớp." in html
    assert "25/12/2026" in html
    assert "Trong app:" not in html  # only one figure when matched
    assert "Các lần đối chiếu" in html
    assert NO_CHECK_TEXT not in html
    assert SYNC_NOTE not in html
    assert SIGN_NOTE not in html
    assert ENTERED_AFTER_NOTE not in html
    assert BEFORE_START_TEXT not in html
    assert NO_ENTRIES_TEXT not in html
    assert LATER_ENTRIES_HEADING not in html
    assert "Ghi khoản còn thiếu" not in html
    assert "Xóa lần đối chiếu này" in html
    assert "18300000" not in " ".join(_hrefs(html))

    list_after = owner.get(ADMIN_WALLETS).content.decode()
    assert f'<a href="{_checks_url(bank.pk)}">Khớp đến 25/12/2026</a>' in list_after
    change_after = owner.get(f"{ADMIN_WALLETS}{bank.pk}/change/").content.decode()
    assert f'<a href="{_checks_url(bank.pk)}">Khớp đến 25/12/2026</a>' in change_after


def test_walkthrough_2_duplicate_entry_hint_and_link_and_delete_fixes_check(
    owner: Client, clock: FakeClock
) -> None:
    bank = make_wallet(
        "Ngân hàng A",
        wallet_type=WalletType.BANK,
        opened_on=START,
        opening_balance="18300000",
    )
    food = make_category("Ăn uống thử")
    services.create_wallet_check(
        bank.pk, mode=PRIVATE, now=DEC_25_NOON, balance="18300000", checked_on=date(2026, 12, 25)
    )
    clock.current = DEC_31_NOON
    other_spend = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_31_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=food.pk,
        amount="250000",
        occurred_on=date(2026, 12, 26),
        note="Mua đồ",
    )
    dinner1 = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_31_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=food.pk,
        amount="250000",
        occurred_on=date(2026, 12, 28),
        note="Ăn tối",
    )
    dinner2 = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_31_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=food.pk,
        amount="250000",
        occurred_on=date(2026, 12, 28),
        note="Ăn tối lần 2",
    )
    # App balance on 31/12: 18 300 000 - 750 000 = 17 550 000. Bank 17 800 000 -> d = +250 000.
    resp = owner.post(_checks_url(bank.pk), {"checked_on": "2026-12-31", "balance": "17800000"})
    assert resp.status_code == 302
    check_31 = WalletCheck.objects.filter(wallet=bank, checked_on=date(2026, 12, 31)).get()
    assert resp["Location"] == _check_url(bank.pk, check_31.pk)

    page = owner.get(_check_url(bank.pk, check_31.pk))
    html = page.content.decode()
    assert (
        "Thực tế nhiều hơn app 250 000 VND: có thể thiếu một khoản thu, "
        "hoặc một khoản chi bị ghi thừa."
    ) in html
    assert "Thực tế ít hơn app" not in html
    assert SYNC_NOTE in html
    assert "17 800 000 VND" in html
    assert "17 550 000 VND" in html
    assert "Giao dịch từ lần khớp ngày 25/12/2026 đến 31/12/2026" in html
    assert "Chưa có lần nào khớp trước đó" not in html
    assert HINT_EXTRA in html
    assert "Khớp." not in html
    assert NO_ENTRIES_TEXT not in html
    assert "sau đó đã khớp" not in html
    assert SIGN_NOTE not in html
    assert ENTERED_AFTER_NOTE not in html
    assert BEFORE_START_TEXT not in html
    assert LATER_ENTRIES_HEADING not in html
    assert escape(services.WalletClosed.public_message) not in html
    assert "Đang hiện 200 giao dịch" not in html
    assert "Đang hiện 20 gợi ý mới nhất." not in html
    # Hints appear above the full transactions list.
    assert html.index(HINT_EXTRA) < html.index(
        "Giao dịch từ lần khớp ngày 25/12/2026 đến 31/12/2026"
    )
    # Duplicate entries (all three 250k within 3 days!) get "Có thể trùng" instead of "Xóa".
    for entry in (other_spend, dinner1, dinner2):
        assert f'<a href="{ADMIN_DUPLICATES}?entry={entry.pk}">Có thể trùng</a>' in html
        assert f"{ADMIN_LEDGER}{entry.pk}/delete/" not in html
    assert "250000" not in " ".join(_hrefs(html))

    # Open the duplicates link for dinner2, delete dinner2 there, re-open check -> Khớp.
    dup_page = owner.get(f"{ADMIN_DUPLICATES}?entry={dinner2.pk}")
    assert dup_page.status_code == 200
    assertContains(dup_page, "Ăn tối lần 2")
    m = re.search(rf'href="({ADMIN_LEDGER}{dinner2.pk}/delete/\?[^"]+)"', dup_page.content.decode())
    assert m is not None
    del_url = m.group(1).replace("&amp;", "&")
    del_resp = owner.post(del_url, {"post": "yes", **delete_token(owner, del_url)})
    assert del_resp.status_code == 302
    assert del_resp["Location"] == ADMIN_DUPLICATES

    fixed = owner.get(_check_url(bank.pk, check_31.pk)).content.decode()
    assert "Khớp." in fixed
    assert "Thực tế nhiều hơn app" not in fixed


def test_walkthrough_3_missing_expense_prefilled_and_returns_to_matched_check(
    owner: Client, clock: FakeClock
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START, opening_balance="500000")
    other_wallet = make_wallet("Ví phụ", opened_on=START, opening_balance="0")
    other_cat = make_category("Khác thử")
    # App has 500 000, cash counted 463 000 -> d = -37 000.
    chk = _make_later_day_check(cash, checked_on=date(2026, 12, 25), balance=463_000)
    page = owner.get(_check_url(cash.pk, chk.pk))
    html = page.content.decode()
    assert (
        "Thực tế ít hơn app 37 000 VND: có thể thiếu một khoản chi, hoặc một khoản thu bị ghi thừa."
    ) in html
    assert "Thực tế nhiều hơn app" not in html
    assert SYNC_NOTE in html
    assert "Chưa có lần nào khớp trước đó, nên đây là mọi giao dịch của ví đến ngày đó." in html
    assert (
        f'<a href="{ADMIN_WALLETS}{cash.pk}/change/">Số dư đầu</a> '
        "là 500 000 VND: kiểm tra cả số này." in html
    )
    assert NO_ENTRIES_TEXT in html
    missing_url = f"{ADMIN_LEDGER}add/?check={chk.pk}"
    assert re.search(
        rf'<a\b[^>]*class="button"[^>]*href="{re.escape(missing_url)}"[^>]*>'
        r"Ghi khoản còn thiếu</a>",
        html,
    )
    assert "37000" not in " ".join(_hrefs(html))

    # Open prefilled add form; nothing saved yet.
    add_page = owner.get(missing_url)
    assert add_page.status_code == 200
    form = add_page.context["adminform"].form
    assert form.initial["flow"] == LedgerFlow.EXPENSE
    assert str(form.initial["wallet"]) == str(cash.pk)
    assert form.initial["amount"] == "37000"
    assert form.initial["occurred_on"] == date(2026, 12, 25)
    assert "category" not in form.initial
    assert "note" not in form.initial
    assert not LedgerEntry.objects.exists()
    assert other_wallet.pk != cash.pk
    diff_field = _difference_field(add_page.content.decode())
    assert diff_field == {"pv_difference": "-37000"}

    saved = owner.post(
        missing_url,
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "37000",
            "category": str(other_cat.pk),
            "occurred_on": "2026-12-25",
            "note": "",
            **diff_field,
        },
    )
    assert saved.status_code == 302
    assert saved["Location"] == _check_url(cash.pk, chk.pk)
    assert "Khớp." in owner.get(_check_url(cash.pk, chk.pk)).content.decode()


def test_walkthrough_4_and_5_wrong_way_and_other_wallet_hints_and_transfer_text(
    owner: Client, clock: FakeClock
) -> None:
    bank = make_wallet(
        "Ngân hàng A", wallet_type=WalletType.BANK, opened_on=START, opening_balance="1000000"
    )
    cash = make_wallet("Tiền mặt", opened_on=START, opening_balance="1000000")
    expense = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)

    # Walk-through 4: refund of 100 000 as Chi -> app 900 000, real 1 100 000 -> d = +200 000.
    refund = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_25_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=expense.pk,
        amount="100000",
        occurred_on=date(2026, 12, 20),
        note="Hoàn tiền",
    )
    chk4 = services.create_wallet_check(
        bank.pk, mode=PRIVATE, now=DEC_25_NOON, balance="1100000", checked_on=date(2026, 12, 25)
    )
    html4 = owner.get(_check_url(bank.pk, chk4.pk)).content.decode()
    assert HINT_WRONG_WAY in html4
    assert HINT_WRONG_WAY_TRANSFER not in html4
    # Fix via change link with ?check= -> returns to check page -> Khớp.
    change_url = f"{ADMIN_LEDGER}{refund.pk}/change/?check={chk4.pk}"
    assert f'<a href="{change_url}">Sửa</a>' in html4
    tok = change_token(owner, change_url)
    fixed = owner.post(
        change_url,
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(bank.pk),
            "amount": "100000",
            "category": str(income.pk),
            "occurred_on": "2026-12-20",
            "note": "Hoàn tiền",
            **tok,
        },
    )
    assert fixed.status_code == 302
    assert fixed["Location"] == _check_url(bank.pk, chk4.pk)
    assert "Khớp." in owner.get(_check_url(bank.pk, chk4.pk)).content.decode()

    # Transfer wrong_way uses its own text.
    xfer_w1 = make_wallet("Ví gửi", opened_on=START, opening_balance="500000")
    xfer_w2 = make_wallet("Ví nhận", opened_on=START, opening_balance="500000")
    transfer(xfer_w1, xfer_w2, "100000", occurred_on=date(2026, 12, 10))
    # App balance for xfer_w1 is 400 000; if reversed it would be 600 000 -> d = +200 000.
    chk_xfer = services.create_wallet_check(
        xfer_w1.pk, mode=PRIVATE, now=DEC_25_NOON, balance="600000", checked_on=date(2026, 12, 15)
    )
    html_xfer = owner.get(_check_url(xfer_w1.pk, chk_xfer.pk)).content.decode()
    assert HINT_WRONG_WAY_TRANSFER in html_xfer
    assert HINT_WRONG_WAY not in html_xfer

    # Walk-through 5: lunch paid by card (bank), entered under cash -> checking bank hints it.
    lunch = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_25_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=cash.pk,
        category_id=expense.pk,
        amount="150000",
        occurred_on=date(2026, 12, 25),
        note="Ăn trưa",
    )
    # Bank balance is 1 100 000; real is 950 000 -> d = -150 000.
    chk5 = services.create_wallet_check(
        bank.pk, mode=PRIVATE, now=DEC_25_NOON, balance="950000", checked_on=date(2026, 12, 25)
    )
    html5 = owner.get(_check_url(bank.pk, chk5.pk)).content.decode()
    assert HINT_OTHER_WALLET in html5
    assert "Ăn trưa" in html5
    assert f'<a href="{ADMIN_LEDGER}{lunch.pk}/change/?check={chk5.pk}">Sửa</a>' in html5


def test_walkthrough_6_credit_card_sign_warning_only_for_positive_figure_and_delete(
    owner: Client, clock: FakeClock
) -> None:
    card = make_wallet(
        "Thẻ tín dụng",
        wallet_type=WalletType.CREDIT_CARD,
        opened_on=START,
        opening_balance="-2000000",
    )
    positive = services.create_wallet_check(
        card.pk, mode=PRIVATE, now=DEC_25_NOON, balance="2000000", checked_on=date(2026, 12, 25)
    )
    html_pos = owner.get(_check_url(card.pk, positive.pk)).content.decode()
    assert SIGN_NOTE in html_pos

    # Delete it at once -> redirects to wallet checks page with message.
    deleted = owner.post(_check_url(card.pk, positive.pk))
    assert deleted.status_code == 302
    assert deleted["Location"] == _checks_url(card.pk)
    assert not WalletCheck.objects.filter(pk=positive.pk).exists()
    after_delete = owner.get(_checks_url(card.pk))
    assertContains(after_delete, DELETED_TEXT)
    assertContains(after_delete, NO_CHECK_TEXT)

    # Re-enter with minus -> Khớp.
    ok = owner.post(_checks_url(card.pk), {"checked_on": "2026-12-25", "balance": "-2000000"})
    assert ok.status_code == 302
    assert "Khớp." in owner.get(ok["Location"]).content.decode()

    # Negative typed against positive app balance -> sign text MUST NOT appear.
    pos_wallet = make_wallet("Ví dương", opened_on=START, opening_balance="2000000")
    neg_chk = services.create_wallet_check(
        pos_wallet.pk,
        mode=PRIVATE,
        now=DEC_25_NOON,
        balance="-2000000",
        checked_on=date(2026, 12, 25),
    )
    html_neg = owner.get(_check_url(pos_wallet.pk, neg_chk.pk)).content.decode()
    assert SIGN_NOTE not in html_neg


def test_walkthrough_7_editing_old_entry_flips_wallet_list_and_later_match_notice(
    owner: Client, clock: FakeClock
) -> None:
    bank = make_wallet("Ngân hàng A", opened_on=START, opening_balance="1000000")
    cat = make_category()
    entry = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_25_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=cat.pk,
        amount="100000",
        occurred_on=date(2026, 12, 20),
    )
    chk_25 = services.create_wallet_check(
        bank.pk, mode=PRIVATE, now=DEC_25_NOON, balance="900000", checked_on=date(2026, 12, 25)
    )
    assert "Khớp đến 25/12/2026" in owner.get(ADMIN_WALLETS).content.decode()

    # In January, edit the 20/12 entry by 50 000 -> list now shows Lệch 50 000 VND (25/12/2026).
    clock.current = JAN_05_NOON
    services.update_ledger_entry(
        entry.pk, mode=PRIVATE, now=JAN_05_NOON, changes={"amount": "150000"}
    )
    assert "Lệch 50 000 VND (25/12/2026)" in owner.get(ADMIN_WALLETS).content.decode()

    # A newer check on 31/12 agrees -> wallet list agrees, and viewing 25/12 shows later_match text.
    services.create_wallet_check(
        bank.pk, mode=PRIVATE, now=JAN_05_NOON, balance="850000", checked_on=date(2026, 12, 31)
    )
    assert "Khớp đến 31/12/2026" in owner.get(ADMIN_WALLETS).content.decode()
    old_html = owner.get(_check_url(bank.pk, chk_25.pk)).content.decode()
    assert "Lần đối chiếu ngày 31/12/2026 sau đó đã khớp, nên có thể bỏ qua lần này." in old_html


# --- Page edge cases: 201 entries, 21 hints, closed, before_start, escaping, same-day --------


def test_201_entries_caps_table_at_200_newest_keeps_older_hint_and_escapes_html(
    owner: Client, clock: FakeClock
) -> None:
    wallet = make_wallet("Ví <b>đặc biệt</b>", opened_on=START, opening_balance="50000000")
    cat = make_category()

    # 201 entries: 1st entry on Jan 2 is 999 999 (older than 200th, still found as a hint!),
    # 200 entries from Feb 1 onwards with unique small amounts, newest with HTML note.
    old_hint = book(wallet, cat, "999999", occurred_on=date(2026, 1, 2))
    entries_bulk = [
        LedgerEntry(
            flow=LedgerFlow.EXPENSE,
            wallet=wallet,
            category=cat,
            amount=1000 + i,
            occurred_on=date(2026, 2, 1) + timedelta(days=i),
            note="<b>Lưu ý</b>" if i == 199 else f"Mục {i}",
        )
        for i in range(200)
    ]
    LedgerEntry.objects.bulk_create(entries_bulk)
    app_balance = 50_000_000 - 999_999 - sum(1000 + i for i in range(200))
    chk = services.create_wallet_check(
        wallet.pk,
        mode=PRIVATE,
        now=DEC_25_NOON,
        balance=str(app_balance + 999_999),
        checked_on=date(2026, 12, 25),
    )
    html = owner.get(_check_url(wallet.pk, chk.pk)).content.decode()
    assert "Đang hiện 200 giao dịch mới nhất trong 201." in html
    assert f'<a href="{ADMIN_LEDGER}?wallet={wallet.pk}">Xem tất cả</a>' in html

    # Tables on page: 0 = hints, 1 = entries, 2 = history.
    hints_tbody, entries_tbody, history_tbody = _tbodies(html)
    hint_rows = _row_cells(hints_tbody)
    assert len(hint_rows) == 1
    assert hint_rows[0][0] == HINT_EXTRA
    assert "999 999 VND" in hint_rows[0][5]
    assert f"{ADMIN_LEDGER}{old_hint.pk}/change/?check={chk.pk}" in hint_rows[0][8]

    entry_rows = _row_cells(entries_tbody)
    assert len(entry_rows) == 200
    expected_notes = ["&lt;b&gt;Lưu ý&lt;/b&gt;", *(f"Mục {i}" for i in range(198, -1, -1))]
    assert [row[5] for row in entry_rows] == expected_notes
    assert "999 999 VND" not in entries_tbody
    assert len(_row_cells(history_tbody)) == 1

    # HTML escaped in wallet name and entry note.
    assert "&lt;b&gt;đặc biệt&lt;/b&gt;" in html
    assert "<b>đặc biệt</b>" not in html
    assert "<b>Lưu ý</b>" not in html
    assert '<th scope="col">Ngày</th>' in html
    assert "overflow-x: auto" in html
    assert "Đang hiện 20 gợi ý mới nhất." not in html


def test_21_hints_caps_table_at_20_newest_in_order(owner: Client, clock: FakeClock) -> None:
    cat = make_category()
    w_hints = make_wallet("Ví nhiều gợi ý", opened_on=START, opening_balance="1000000")
    LedgerEntry.objects.bulk_create(
        [
            LedgerEntry(
                flow=LedgerFlow.EXPENSE,
                wallet=w_hints,
                category=cat,
                amount=10_000,
                occurred_on=date(2026, 1, 1) + timedelta(days=i * 5),
                note=f"Gợi ý {i}",
            )
            for i in range(21)
        ]
    )
    # App balance = 790 000; real = 800 000 -> d = +10 000 -> all 21 are EXTRA hints.
    chk_hints = services.create_wallet_check(
        w_hints.pk, mode=PRIVATE, now=DEC_25_NOON, balance="800000", checked_on=date(2026, 12, 25)
    )
    html_hints = owner.get(_check_url(w_hints.pk, chk_hints.pk)).content.decode()
    assert "Đang hiện 20 gợi ý mới nhất." in html_hints
    hints_tbody, entries_tbody, _ = _tbodies(html_hints)
    hint_rows = _row_cells(hints_tbody)
    assert len(hint_rows) == 20
    assert all(row[0] == HINT_EXTRA for row in hint_rows)
    assert [row[6] for row in hint_rows] == [f"Gợi ý {i}" for i in range(20, 0, -1)]
    assert len(_row_cells(entries_tbody)) == 21


def test_hints_table_puts_hint_first_entries_omits_it_and_result_buttons_match(
    owner: Client, clock: FakeClock
) -> None:
    wallet = make_wallet("Ví kiểm tra bảng", opened_on=START, opening_balance="1000000")
    cat = make_category("Chi thử bảng")
    # 100 000 -> -2s = +200 000 (wrong way); 200 000 -> -s = +200 000 (extra).
    book(wallet, cat, "100000", occurred_on=date(2026, 12, 10))
    book(wallet, cat, "200000", occurred_on=date(2026, 12, 11))
    # App balance = 700 000; real = 900 000 -> d = +200 000.
    chk = services.create_wallet_check(
        wallet.pk, mode=PRIVATE, now=DEC_25_NOON, balance="900000", checked_on=date(2026, 12, 25)
    )
    html = owner.get(_check_url(wallet.pk, chk.pk)).content.decode()

    hints_thead, entries_thead, _ = _theads(html)
    assert _head_cells(hints_thead) == [
        "Gợi ý",
        "Ngày",
        "Loại",
        "Ví",
        "Danh mục",
        "Số tiền",
        "Ghi chú",
        "Nhập lúc",
        "Thao tác",
    ]
    assert _head_cells(entries_thead) == [
        "Ngày",
        "Loại",
        "Ví",
        "Danh mục",
        "Số tiền",
        "Ghi chú",
        "Nhập lúc",
        "Thao tác",
    ]
    assert "Gợi ý" not in _head_cells(entries_thead)

    hints_tbody, entries_tbody, _ = _tbodies(html)
    hint_rows = _row_cells(hints_tbody)
    assert [row[0] for row in hint_rows] == [HINT_EXTRA, HINT_WRONG_WAY]
    assert [row[1] for row in hint_rows] == ["11/12/2026", "10/12/2026"]
    hint_first_tds = re.findall(r"<tr>\s*(<td[^>]*>)", hints_tbody)
    assert len(hint_first_tds) == 2
    assert all(_style_props(td).get("min-width") == "12rem" for td in hint_first_tds)

    entry_rows = _row_cells(entries_tbody)
    assert len(entry_rows) == 2
    assert all(len(row) == 8 for row in entry_rows)
    assert [row[0] for row in entry_rows] == ["11/12/2026", "10/12/2026"]
    assert HINT_EXTRA not in entries_tbody
    assert HINT_WRONG_WAY not in entries_tbody

    # The two action buttons under the result share sizing/alignment styles and keep theme classes.
    actions_match = re.search(
        r"(<div\b[^>]*>)\s*(<a\b[^>]*>Ghi khoản còn thiếu</a>)\s*"
        r"(<form\b[^>]*>.*?(<button\b[^>]*>Xóa lần đối chiếu này</button>).*?</form>)\s*</div>",
        html,
        re.DOTALL,
    )
    assert actions_match is not None
    wrapper_tag, link_tag, form_html, button_tag = actions_match.groups()
    wrapper_style = _style_props(wrapper_tag)
    assert wrapper_style.get("display") == "flex"
    assert wrapper_style.get("align-items") == "center"

    assert 'class="button"' in link_tag
    assert 'class="button"' in button_tag
    link_style = _style_props(link_tag)
    button_style = _style_props(button_tag)
    for prop in (
        "display",
        "box-sizing",
        "margin",
        "padding",
        "font-family",
        "font-size",
        "line-height",
    ):
        assert link_style.get(prop), f"missing {prop} on link"
        assert link_style[prop] == button_style.get(prop), f"mismatch on {prop}"
    assert link_style["margin"] == "0"
    assert link_style.get("text-decoration") == "none"
    assert "background" not in link_style
    assert "color" not in link_style
    assert "background" not in button_style
    assert "color" not in button_style
    form_tag = form_html.split(">", 1)[0] + ">"
    assert _style_props(form_tag).get("margin") == "0"


def test_closed_wallet_off_notice_and_no_missing_entry_button_or_prefill(
    owner: Client, clock: FakeClock
) -> None:
    closed_w = make_wallet("Ví đóng", opened_on=START, opening_balance="100000")
    services.update_wallet(closed_w.pk, mode=PRIVATE, now=DEC_25_NOON, changes={"closed": True})
    chk_closed_off = services.create_wallet_check(
        closed_w.pk, mode=PRIVATE, now=DEC_25_NOON, balance="90000", checked_on=date(2026, 12, 24)
    )
    chk_closed_ok = services.create_wallet_check(
        closed_w.pk, mode=PRIVATE, now=DEC_25_NOON, balance="100000", checked_on=date(2026, 12, 25)
    )
    html_closed_off = owner.get(_check_url(closed_w.pk, chk_closed_off.pk)).content.decode()
    assert escape(services.WalletClosed.public_message) in html_closed_off
    assert "Ghi khoản còn thiếu" not in html_closed_off
    closed_add = owner.get(f"{ADMIN_LEDGER}add/?check={chk_closed_off.pk}")
    assert "amount" not in closed_add.context["adminform"].form.initial
    html_closed_ok = owner.get(_check_url(closed_w.pk, chk_closed_ok.pk)).content.decode()
    assert escape(services.WalletClosed.public_message) not in html_closed_ok


def test_before_start_check_shows_only_uncomparable_notice(owner: Client, clock: FakeClock) -> None:
    moved = make_wallet("Ví dời ngày", opened_on=date(2026, 12, 1), opening_balance="0")
    cat = make_category("Chi thử")
    chk_before = services.create_wallet_check(
        moved.pk, mode=PRIVATE, now=DEC_25_NOON, balance="0", checked_on=date(2026, 12, 2)
    )
    services.update_wallet(
        moved.pk, mode=PRIVATE, now=DEC_25_NOON, changes={"opened_on": date(2026, 12, 5)}
    )
    html_before = owner.get(_check_url(moved.pk, chk_before.pk)).content.decode()
    assert BEFORE_START_TEXT in html_before
    assert "Khớp." not in html_before
    assert SYNC_NOTE not in html_before
    assert NO_ENTRIES_TEXT not in html_before
    assert "Ghi khoản còn thiếu" not in html_before

    # before_start check on add/?check= has no pv_difference field and does not refuse saves.
    add_before = owner.get(f"{ADMIN_LEDGER}add/?check={chk_before.pk}")
    assert not _has_difference_field(add_before.content.decode())
    saved_before = owner.post(
        f"{ADMIN_LEDGER}add/?check={chk_before.pk}",
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(moved.pk),
            "amount": "10000",
            "category": str(cat.pk),
            "occurred_on": "2026-12-25",
            "note": "Sau ngày bắt đầu",
        },
    )
    assert saved_before.status_code == 302
    assert LedgerEntry.objects.filter(note="Sau ngày bắt đầu").exists()


def test_same_day_matched_check_lists_later_entries_with_duplicates_link(
    owner: Client, clock: FakeClock
) -> None:
    cat = make_category()
    same_w = make_wallet("Ví cùng ngày", opened_on=START, opening_balance="500000")
    chk_same = _make_raw_check(
        same_w,
        checked_on=date(2026, 12, 25),
        balance=500_000,
        check_id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 1),
    )
    later1 = _make_raw_entry(
        entry_id=uuid7_at(datetime(2026, 12, 25, 6, 0, tzinfo=UTC), 2),
        flow=LedgerFlow.EXPENSE,
        wallet=same_w,
        category=cat,
        amount=30_000,
        occurred_on=date(2026, 12, 25),
        note="Trà sữa",
    )
    later2 = _make_raw_entry(
        entry_id=uuid7_at(datetime(2026, 12, 25, 7, 0, tzinfo=UTC), 3),
        flow=LedgerFlow.EXPENSE,
        wallet=same_w,
        category=cat,
        amount=30_000,
        occurred_on=date(2026, 12, 25),
        note="Trà sữa lần 2",
    )
    html_same = owner.get(_check_url(same_w.pk, chk_same.pk)).content.decode()
    assert "Khớp." in html_same
    assert LATER_ENTRIES_HEADING in html_same
    assert "Trà sữa" in html_same
    assert f'<a href="{ADMIN_DUPLICATES}?entry={later1.pk}">Có thể trùng</a>' in html_same
    assert f'<a href="{ADMIN_DUPLICATES}?entry={later2.pk}">Có thể trùng</a>' in html_same
    assert f"{ADMIN_LEDGER}{later1.pk}/delete/" not in html_same


# --- Form errors, permissions, HTTP methods, 404s -------------------------------------------


def test_check_form_errors_show_on_fields_and_hide_result_when_checks_exist(
    owner: Client, clock: FakeClock
) -> None:
    wallet = make_wallet("Ngân hàng", opened_on=date(2026, 6, 1), opening_balance="0")
    bad_cases = (
        (
            {"checked_on": "2026-12-25", "balance": ""},
            "balance",
            services.InvalidWalletAmount.public_message,
        ),
        (
            {"checked_on": "2026-12-25", "balance": "abc"},
            "balance",
            services.InvalidWalletAmount.public_message,
        ),
        (
            {"checked_on": "2026-12-25", "balance": "12.5"},
            "balance",
            services.InvalidWalletAmount.public_message,
        ),
        (
            {"checked_on": "2026-12-25", "balance": "1000000000000000"},
            "balance",
            services.FinanceAmountOutOfRange.public_message,
        ),
        (
            {"checked_on": "2026-12-26", "balance": "0"},
            "checked_on",
            services.InvalidCheckDate.public_message,
        ),
        (
            {"checked_on": "2026-05-31", "balance": "0"},
            "checked_on",
            services.CheckBeforeWalletStart.public_message,
        ),
        (
            {"checked_on": "not-a-date", "balance": "0"},
            "checked_on",
            "Ngày viết như 29/12/2026 (ngày/tháng/năm).",
        ),
    )
    for payload, field, expected_msg in bad_cases:
        resp = owner.post(_checks_url(wallet.pk), payload)
        assert resp.status_code == 200
        assert expected_msg in list(resp.context["form"].errors[field])
        assertContains(resp, expected_msg)
        # No check exists yet -> shows "Chưa đối chiếu lần nào." and no result section.
        assert NO_CHECK_TEXT in resp.content.decode()
    assert not WalletCheck.objects.exists()

    # Empty checked_on defaults to today.
    ok = owner.post(_checks_url(wallet.pk), {"checked_on": "", "balance": "0"})
    assert ok.status_code == 302
    chk = WalletCheck.objects.get(wallet=wallet)
    assert chk.checked_on == date(2026, 12, 25)

    # Refused POST when checks already exist: shows errors and history, NO result section,
    # NO delete button, and NO "Chưa đối chiếu lần nào.".
    refused = owner.post(_checks_url(wallet.pk), {"checked_on": "2026-12-25", "balance": "bad"})
    assert refused.status_code == 200
    html_refused = refused.content.decode()
    assert services.InvalidWalletAmount.public_message in html_refused
    assert "Các lần đối chiếu" in html_refused
    assert "25/12/2026" in html_refused
    assert "Kết quả ngày" not in html_refused
    assert "Xóa lần đối chiếu này" not in html_refused
    assert "Khớp." not in html_refused
    assert NO_CHECK_TEXT not in html_refused


def test_check_views_methods_and_404(owner: Client, clock: FakeClock) -> None:
    wallet = make_wallet("Ngân hàng", opened_on=date(2026, 6, 1), opening_balance="0")
    other = make_wallet("Ví khác", opened_on=date(2026, 6, 1), opening_balance="0")
    chk = services.create_wallet_check(
        wallet.pk, mode=PRIVATE, now=DEC_25_NOON, balance="0", checked_on=date(2026, 12, 25)
    )

    # HTTP 405 on unsupported methods.
    assert owner.put(_checks_url(wallet.pk)).status_code == 405
    assert owner.delete(_checks_url(wallet.pk)).status_code == 405
    assert owner.put(_check_url(wallet.pk, chk.pk)).status_code == 405
    assert owner.delete(_check_url(wallet.pk, chk.pk)).status_code == 405

    # 404 for unknown wallet, unknown check, check of another wallet, trashed wallet.
    missing = new_id()
    assert owner.get(_checks_url(missing)).status_code == 404
    assert owner.post(_checks_url(missing), {"balance": "0"}).status_code == 404
    assert owner.get(_check_url(wallet.pk, missing)).status_code == 404
    assert owner.post(_check_url(wallet.pk, missing)).status_code == 404
    assert owner.get(_check_url(other.pk, chk.pk)).status_code == 404
    assert owner.post(_check_url(other.pk, chk.pk)).status_code == 404
    assert WalletCheck.objects.filter(pk=chk.pk).exists()

    trashed = make_wallet("Ví rác", opened_on=START, opening_balance="0")
    trashed_chk = services.create_wallet_check(
        trashed.pk, mode=PRIVATE, now=DEC_25_NOON, balance="0", checked_on=date(2026, 12, 25)
    )
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=DEC_25_NOON)
    assert owner.get(_checks_url(trashed.pk)).status_code == 404
    assert owner.post(_checks_url(trashed.pk), {"balance": "0"}).status_code == 404
    assert owner.get(_check_url(trashed.pk, trashed_chk.pk)).status_code == 404
    assert owner.post(_check_url(trashed.pk, trashed_chk.pk)).status_code == 404


def test_check_views_permissions(owner: Client, clock: FakeClock) -> None:
    wallet = make_wallet("Ngân hàng", opened_on=date(2026, 6, 1), opening_balance="0")
    chk = services.create_wallet_check(
        wallet.pk, mode=PRIVATE, now=DEC_25_NOON, balance="0", checked_on=date(2026, 12, 25)
    )
    assert Client().get(_checks_url(wallet.pk)).status_code == 302
    assert Client().get(_check_url(wallet.pk, chk.pk)).status_code == 302

    user = get_user_model().objects.get()
    user.is_superuser = False
    user.save(update_fields=["is_superuser"])
    assert owner.get(_checks_url(wallet.pk)).status_code == 403
    assert owner.post(_checks_url(wallet.pk), {"balance": "0"}).status_code == 403
    assert owner.get(_check_url(wallet.pk, chk.pk)).status_code == 403
    assert owner.post(_check_url(wallet.pk, chk.pk)).status_code == 403

    user.user_permissions.add(Permission.objects.get(codename="view_wallet"))
    assert owner.get(_checks_url(wallet.pk)).status_code == 200
    assert owner.get(_check_url(wallet.pk, chk.pk)).status_code == 200
    assert owner.post(_checks_url(wallet.pk), {"balance": "0"}).status_code == 403
    assert owner.post(_check_url(wallet.pk, chk.pk)).status_code == 403

    user.user_permissions.add(Permission.objects.get(codename="change_wallet"))
    assert owner.post(_checks_url(wallet.pk), {"balance": "0"}).status_code == 302
    assert owner.post(_check_url(wallet.pk, chk.pk)).status_code == 302


# --- ?entry= on duplicates page --------------------------------------------------------------


def test_duplicates_entry_query_shows_51st_group_and_handles_bad_or_non_group_ids(
    owner: Client, clock: FakeClock
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START)
    cat = make_category()
    oldest_pair: tuple[LedgerEntry, LedgerEntry] | None = None
    for index in range(51):
        amount = str(10_000 + index * 1_000)
        day = date(2026, 1, 1) + timedelta(days=index)
        first = book(cash, cat, amount, occurred_on=day)
        second = book(cash, cat, amount, occurred_on=day)
        if index == 0:
            oldest_pair = (first, second)
    assert oldest_pair is not None
    single = book(cash, cat, "999999", occurred_on=date(2026, 12, 1))

    ids = duplicates.grouped_ids(mode=PUBLIC)
    assert oldest_pair[0].pk in ids
    assert single.pk not in ids

    # 51st group (not in top 50!) opens cleanly with wallet names and no limit banner.
    only_51st = owner.get(f"{ADMIN_DUPLICATES}?entry={oldest_pair[0].pk}")
    assert only_51st.status_code == 200
    html_51 = only_51st.content.decode()
    assert html_51.count("</section>") == 1
    assert f"Tiền mặt {MARK}" in html_51
    assert "10 000 VND" in html_51
    assert "Đang hiện 50 nhóm" not in html_51

    # Bad id, unknown id, or non-grouped entry id -> whole list (50 groups + limit notice).
    for query in ("not-a-uuid", str(new_id()), str(single.pk)):
        whole = owner.get(f"{ADMIN_DUPLICATES}?entry={query}")
        assert whole.status_code == 200
        html_whole = whole.content.decode()
        assert html_whole.count("</section>") == 50
        assert "Đang hiện 50 nhóm mới nhất trong 51 nhóm." in html_whole


# --- Add form refusal, entered_after, prefill & way back -------------------------------------


def test_add_form_refuses_when_check_matched_double_submit_and_after_sync_arrival(
    owner: Client, clock: FakeClock
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START, opening_balance="500000")
    cat = make_category("Chi thử")
    chk = _make_later_day_check(cash, checked_on=date(2026, 12, 25), balance=463_000, seq=1)
    add_url = f"{ADMIN_LEDGER}add/?check={chk.pk}"
    diff_field = _difference_field(owner.get(add_url).content.decode())
    payload = {
        "flow": LedgerFlow.EXPENSE,
        "wallet": str(cash.pk),
        "amount": "37000",
        "category": str(cat.pk),
        "occurred_on": "2026-12-25",
        "note": "Quên ghi",
        **diff_field,
    }

    # First press saves and goes back to the check.
    first = owner.post(add_url, payload)
    assert first.status_code == 302
    assert first["Location"] == _check_url(cash.pk, chk.pk)
    assert LedgerEntry.objects.count() == 1

    # Second press on the same URL: refused with matched message, nothing written.
    before_sync = SyncChange.objects.count()
    second = owner.post(add_url, payload)
    assert second.status_code == 200
    assertContains(second, ALREADY_MATCHED_TEXT)
    assert LedgerEntry.objects.count() == 1
    assert SyncChange.objects.count() == before_sync

    # Without ?check=: no pv_difference field and saves normally even though the check agrees.
    plain_get = owner.get(f"{ADMIN_LEDGER}add/")
    assert not _has_difference_field(plain_get.content.decode())
    plain = owner.post(
        f"{ADMIN_LEDGER}add/", {k: v for k, v in payload.items() if k != "pv_difference"}
    )
    assert plain.status_code == 302
    assert plain["Location"] == ADMIN_LEDGER
    assert LedgerEntry.objects.count() == 2

    # Missing entry arrives from sync/other tab before owner saves -> refused, nothing written.
    w2 = make_wallet("Ví hai", opened_on=START, opening_balance="200000")
    chk2 = _make_later_day_check(w2, checked_on=date(2026, 12, 25), balance=150_000, seq=2)
    diff2 = _difference_field(owner.get(f"{ADMIN_LEDGER}add/?check={chk2.pk}").content.decode())
    services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_25_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=w2.pk,
        category_id=cat.pk,
        amount="50000",
        occurred_on=date(2026, 12, 25),
    )
    before_count = LedgerEntry.objects.filter(wallet=w2).count()
    before_sync2 = SyncChange.objects.count()
    refused = owner.post(
        f"{ADMIN_LEDGER}add/?check={chk2.pk}",
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w2.pk),
            "amount": "50000",
            "category": str(cat.pk),
            "occurred_on": "2026-12-25",
            "note": "",
            **diff2,
        },
    )
    assert refused.status_code == 200
    assertContains(refused, ALREADY_MATCHED_TEXT)
    assert LedgerEntry.objects.filter(wallet=w2).count() == before_count
    assert SyncChange.objects.count() == before_sync2


def test_add_form_refuses_when_difference_changed_partial_double_submit_and_tampered_field(
    owner: Client, clock: FakeClock
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START, opening_balance="500000")
    cat = make_category("Chi thử")
    # Off by -37 000 (closing check typed on a later day so partial save keeps prefilled amount).
    chk = _make_later_day_check(cash, checked_on=date(2026, 12, 25), balance=463_000, seq=1)
    add_url = f"{ADMIN_LEDGER}add/?check={chk.pk}"
    opened = owner.get(add_url)
    diff_37k = _difference_field(opened.content.decode())
    assert diff_37k == {"pv_difference": "-37000"}

    # Opening the add form reads the check only once across fieldsets, form, and initial data.
    with CaptureQueriesContext(connection) as add_queries:
        assert owner.get(add_url).status_code == 200
    check_table_queries = [q["sql"] for q in add_queries if '"finance_walletcheck"' in q["sql"]]
    # One `checks.check_detail` call does 2 SELECTs on finance_walletcheck (target + wallet list).
    assert len(check_table_queries) == 2

    # Owner changes amount to 10 000 and presses Save twice -> only 1 entry; 2nd refused with new
    # text; pressing Save a 3rd time from the refused page keeps the posted value and still refuses.
    partial = {
        "flow": LedgerFlow.EXPENSE,
        "wallet": str(cash.pk),
        "amount": "10000",
        "category": str(cat.pk),
        "occurred_on": "2026-12-25",
        "note": "Một phần",
        **diff_37k,
    }
    first = owner.post(add_url, partial)
    assert first.status_code == 302
    assert first["Location"] == _check_url(cash.pk, chk.pk)
    assert LedgerEntry.objects.filter(wallet=cash).count() == 1

    before_sync = SyncChange.objects.count()
    second = owner.post(add_url, partial)
    assert second.status_code == 200
    assertContains(second, DIFFERENCE_CHANGED_TEXT)
    assert ALREADY_MATCHED_TEXT not in second.content.decode()
    assert LedgerEntry.objects.filter(wallet=cash).count() == 1
    assert SyncChange.objects.count() == before_sync
    # The refused page MUST preserve the posted pv_difference (-37000), not refresh to -27000.
    refused_diff = _difference_field(second.content.decode())
    assert refused_diff == {"pv_difference": "-37000"}

    third = owner.post(add_url, {**partial, **refused_diff})
    assert third.status_code == 200
    assertContains(third, DIFFERENCE_CHANGED_TEXT)
    assert LedgerEntry.objects.filter(wallet=cash).count() == 1
    assert SyncChange.objects.count() == before_sync

    # Missing or altered pv_difference field is refused (even when difference is -27 000).
    for bad_diff in (
        {},
        {"pv_difference": ""},
        {"pv_difference": "-99999"},
        {"pv_difference": "x"},
    ):
        bad_resp = owner.post(
            add_url,
            {
                "flow": LedgerFlow.EXPENSE,
                "wallet": str(cash.pk),
                "amount": "27000",
                "category": str(cat.pk),
                "occurred_on": "2026-12-25",
                "note": "Thiếu/sai trường",
                **bad_diff,
            },
        )
        assert bad_resp.status_code == 200
        assertContains(bad_resp, DIFFERENCE_CHANGED_TEXT)
    assert LedgerEntry.objects.filter(wallet=cash).count() == 1

    # Re-opening the form from the check prefills 27 000 and pv_difference=-27000 -> saves, agrees.
    reopened = owner.get(add_url)
    assert reopened.context["adminform"].form.initial["amount"] == "27000"
    diff_27k = _difference_field(reopened.content.decode())
    assert diff_27k == {"pv_difference": "-27000"}
    rest = owner.post(
        add_url,
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "27000",
            "category": str(cat.pk),
            "occurred_on": "2026-12-25",
            "note": "Phần còn lại",
            **diff_27k,
        },
    )
    assert rest.status_code == 302
    assert rest["Location"] == _check_url(cash.pk, chk.pk)
    assert "Khớp." in owner.get(_check_url(cash.pk, chk.pk)).content.decode()

    # An entry arriving in between changes the difference (still off) -> refused with new text.
    w2 = make_wallet("Ví đồng bộ", opened_on=START, opening_balance="500000")
    chk2 = _make_later_day_check(w2, checked_on=date(2026, 12, 25), balance=463_000, seq=2)
    url2 = f"{ADMIN_LEDGER}add/?check={chk2.pk}"
    diff2 = _difference_field(owner.get(url2).content.decode())
    services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_25_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=w2.pk,
        category_id=cat.pk,
        amount="15000",
        occurred_on=date(2026, 12, 25),
    )
    before_w2 = LedgerEntry.objects.filter(wallet=w2).count()
    sync_refused = owner.post(
        url2,
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w2.pk),
            "amount": "37000",
            "category": str(cat.pk),
            "occurred_on": "2026-12-25",
            "note": "Sau đồng bộ",
            **diff2,
        },
    )
    assert sync_refused.status_code == 200
    assertContains(sync_refused, DIFFERENCE_CHANGED_TEXT)
    assert LedgerEntry.objects.filter(wallet=w2).count() == before_w2


def test_add_form_refuses_when_check_deleted_after_opening_but_saves_when_gone_from_start(
    owner: Client, clock: FakeClock
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START, opening_balance="500000")
    cat = make_category("Chi thử")
    chk = _make_later_day_check(cash, checked_on=date(2026, 12, 25), balance=463_000, seq=1)
    add_url = f"{ADMIN_LEDGER}add/?check={chk.pk}"

    # Open the add form while the check exists -> carries pv_difference="-37000".
    opened = owner.get(add_url)
    assert opened.status_code == 200
    diff_field = _difference_field(opened.content.decode())
    assert diff_field == {"pv_difference": "-37000"}

    # The check is deleted in another tab or on the other machine before the owner saves.
    services.delete_wallet_check(chk.pk, mode=PRIVATE)
    payload = {
        "flow": LedgerFlow.EXPENSE,
        "wallet": str(cash.pk),
        "amount": "37000",
        "category": str(cat.pk),
        "occurred_on": "2026-12-25",
        "note": "Sau khi xóa đối chiếu",
        **diff_field,
    }
    before_sync = SyncChange.objects.count()
    first = owner.post(add_url, payload)
    assert first.status_code == 200
    assertContains(first, CHECK_DELETED_TEXT)
    assert not LedgerEntry.objects.filter(wallet=cash).exists()
    assert SyncChange.objects.count() == before_sync

    # Refused page keeps pv_difference with the posted value so a second press is refused too.
    refused_diff = _difference_field(first.content.decode())
    assert refused_diff == {"pv_difference": "-37000"}
    second = owner.post(add_url, {**payload, **refused_diff})
    assert second.status_code == 200
    assertContains(second, CHECK_DELETED_TEXT)
    assert not LedgerEntry.objects.filter(wallet=cash).exists()
    assert SyncChange.objects.count() == before_sync

    # Opening the same address after the check was already gone has no field and saves as normal.
    reopened = owner.get(add_url)
    assert reopened.status_code == 200
    assert not _has_difference_field(reopened.content.decode())
    assert "amount" not in reopened.context["adminform"].form.initial
    plain_saved = owner.post(add_url, {k: v for k, v in payload.items() if k != "pv_difference"})
    assert plain_saved.status_code == 302
    assert plain_saved["Location"] == ADMIN_LEDGER
    assert LedgerEntry.objects.filter(wallet=cash, note="Sau khi xóa đối chiếu").exists()


def test_entered_after_has_no_button_fills_wallet_date_and_flow_and_saves(
    owner: Client, clock: FakeClock
) -> None:
    wallet = make_wallet("Tiền mặt", opened_on=START, opening_balance="500000")
    make_wallet("Ví phụ", opened_on=START, opening_balance="0")
    expense = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)

    # Check at noon (450k), then a same-day entry entered later (-20k -> app 480k, off by -30k).
    chk = _make_raw_check(
        wallet,
        checked_on=date(2026, 12, 25),
        balance=450_000,
        check_id=uuid7_at(datetime(2026, 12, 25, 5, 0, tzinfo=UTC), 1),
    )
    _make_raw_entry(
        entry_id=uuid7_at(datetime(2026, 12, 25, 6, 0, tzinfo=UTC), 2),
        flow=LedgerFlow.EXPENSE,
        wallet=wallet,
        category=expense,
        amount=20_000,
        occurred_on=date(2026, 12, 25),
    )
    html = owner.get(_check_url(wallet.pk, chk.pk)).content.decode()
    assert ENTERED_AFTER_NOTE in html
    assert "Ghi khoản còn thiếu" not in html

    # Direct visit to add/?check=<id> fills wallet, occurred_on, and flow (NO amount), carries
    # pv_difference, and saving from it works.
    add_url = f"{ADMIN_LEDGER}add/?check={chk.pk}"
    add_page = owner.get(add_url)
    assert add_page.status_code == 200
    form = add_page.context["adminform"].form
    assert str(form.initial["wallet"]) == str(wallet.pk)
    assert form.initial["occurred_on"] == date(2026, 12, 25)
    assert form.initial["flow"] == LedgerFlow.EXPENSE
    assert "amount" not in form.initial
    diff_field = _difference_field(add_page.content.decode())
    assert diff_field == {"pv_difference": "-30000"}
    saved = owner.post(
        add_url,
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(wallet.pk),
            "amount": "15000",
            "category": str(expense.pk),
            "occurred_on": "2026-12-25",
            "note": "Khoản trong ngày",
            **diff_field,
        },
    )
    assert saved.status_code == 302
    assert saved["Location"] == _check_url(wallet.pk, chk.pk)
    assert LedgerEntry.objects.filter(note="Khoản trong ngày").exists()

    # Same-day check (both signs): first part through _addanother makes entered_after hold,
    # and the next form fills wallet, date, and flow (no amount), and saves.
    for seq, (balance, expected_flow, cat, expected_next_diff) in enumerate(
        (
            (537_000, LedgerFlow.INCOME, income, "27000"),
            (463_000, LedgerFlow.EXPENSE, expense, "-27000"),
        ),
        start=10,
    ):
        same_wallet = make_wallet(f"Ví cùng ngày {seq}", opened_on=START, opening_balance="500000")
        day = date(2026, 6, 15)
        same_chk = _make_raw_check(
            same_wallet,
            checked_on=day,
            balance=balance,
            check_id=uuid7_at(datetime(2026, 6, 15, 5, 0, tzinfo=UTC), seq),
        )
        same_url = f"{ADMIN_LEDGER}add/?check={same_chk.pk}"
        first_diff = _difference_field(owner.get(same_url).content.decode())
        first_resp = owner.post(
            same_url,
            {
                "flow": expected_flow,
                "wallet": str(same_wallet.pk),
                "amount": "10000",
                "category": str(cat.pk),
                "occurred_on": day.isoformat(),
                "note": f"Phần một {seq}",
                "_addanother": "Save and add another",
                **first_diff,
            },
        )
        assert first_resp.status_code == 302
        assert first_resp["Location"] == same_url

        next_page = owner.get(same_url)
        next_form = next_page.context["adminform"].form
        assert str(next_form.initial["wallet"]) == str(same_wallet.pk)
        assert next_form.initial["occurred_on"] == day
        assert next_form.initial["flow"] == expected_flow
        assert "amount" not in next_form.initial
        next_diff = _difference_field(next_page.content.decode())
        assert next_diff == {"pv_difference": expected_next_diff}

        second_resp = owner.post(
            same_url,
            {
                "flow": expected_flow,
                "wallet": str(same_wallet.pk),
                "amount": "27000",
                "category": str(cat.pk),
                "occurred_on": day.isoformat(),
                "note": f"Phần hai {seq}",
                **next_diff,
            },
        )
        assert second_resp.status_code == 302
        assert second_resp["Location"] == _check_url(same_wallet.pk, same_chk.pk)
        assert LedgerEntry.objects.filter(note=f"Phần hai {seq}").exists()


def test_prefill_directions_and_way_back_add_change_delete_addanother_and_bad_ids(
    owner: Client, clock: FakeClock
) -> None:
    usd = make_wallet(
        "Ví USD",
        currency_id=currency_id("USD"),
        opened_on=START,
        opening_balance="100.00",
    )
    make_wallet("Ví phụ", opened_on=START, opening_balance="0")
    expense = make_category("Chi thử", flow=CategoryFlow.EXPENSE)
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)

    # d > 0 (+12.34 USD) -> prefilled as INCOME 12.34 (later-day closing check).
    chk_pos = _make_later_day_check(usd, checked_on=date(2026, 12, 20), balance=112_34, seq=1)
    form_pos = owner.get(f"{ADMIN_LEDGER}add/?check={chk_pos.pk}").context["adminform"].form
    assert form_pos.initial["flow"] == LedgerFlow.INCOME
    assert str(form_pos.initial["wallet"]) == str(usd.pk)
    assert form_pos.initial["amount"] == "12.34"
    assert form_pos.initial["occurred_on"] == date(2026, 12, 20)

    # d < 0 (-5.05 USD) -> prefilled as EXPENSE 5.05.
    chk_neg = _make_later_day_check(usd, checked_on=date(2026, 12, 21), balance=94_95, seq=2)
    form_neg = owner.get(f"{ADMIN_LEDGER}add/?check={chk_neg.pk}").context["adminform"].form
    assert form_neg.initial["flow"] == LedgerFlow.EXPENSE
    assert str(form_neg.initial["wallet"]) == str(usd.pk)
    assert form_neg.initial["amount"] == "5.05"
    assert form_neg.initial["occurred_on"] == date(2026, 12, 21)

    # Matched check -> NOT prefilled.
    chk_ok = _make_later_day_check(usd, checked_on=date(2026, 12, 22), balance=100_00, seq=3)
    form_ok = owner.get(f"{ADMIN_LEDGER}add/?check={chk_ok.pk}").context["adminform"].form
    assert "amount" not in form_ok.initial
    assert "occurred_on" not in form_ok.initial

    # Save and add another (_addanother): while still off, keeps ?check=, prefills remainder and
    # new pv_difference, and saving the next entry succeeds.
    pos_url = f"{ADMIN_LEDGER}add/?check={chk_pos.pk}"
    pos_diff = _difference_field(owner.get(pos_url).content.decode())
    assert pos_diff == {"pv_difference": "1234"}
    add_another = owner.post(
        pos_url,
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(usd.pk),
            "amount": "1.00",
            "category": str(income.pk),
            "occurred_on": "2026-12-20",
            "note": "Một phần",
            "_addanother": "Save and add another",
            **pos_diff,
        },
    )
    assert add_another.status_code == 302
    assert add_another["Location"] == pos_url
    next_page = owner.get(add_another["Location"])
    next_form = next_page.context["adminform"].form
    assert next_form.initial["amount"] == "11.34"
    next_diff = _difference_field(next_page.content.decode())
    assert next_diff == {"pv_difference": "1134"}

    # When _addanother makes the check agree, it redirects to plain add/ so the next entry saves.
    chk_exact = _make_later_day_check(usd, checked_on=date(2026, 12, 24), balance=106_00, seq=4)
    exact_url = f"{ADMIN_LEDGER}add/?check={chk_exact.pk}"
    exact_diff = _difference_field(owner.get(exact_url).content.decode())
    add_matched = owner.post(
        exact_url,
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(usd.pk),
            "amount": "5.00",
            "category": str(income.pk),
            "occurred_on": "2026-12-24",
            "note": "Đủ khớp",
            "_addanother": "Save and add another",
            **exact_diff,
        },
    )
    assert add_matched.status_code == 302
    assert add_matched["Location"] == f"{ADMIN_LEDGER}add/"
    follow_save = owner.post(
        add_matched["Location"],
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(usd.pk),
            "amount": "1.00",
            "category": str(expense.pk),
            "occurred_on": "2026-12-24",
            "note": "Khoản kế tiếp",
        },
    )
    assert follow_save.status_code == 302
    assert follow_save["Location"] == ADMIN_LEDGER
    assert LedgerEntry.objects.filter(note="Khoản kế tiếp").exists()

    # Add with ?check= -> back to check (carrying the new pv_difference from next_page).
    add_back = owner.post(
        pos_url,
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(usd.pk),
            "amount": "2.00",
            "category": str(income.pk),
            "occurred_on": "2026-12-20",
            "note": "Phần hai",
            **next_diff,
        },
    )
    assert add_back.status_code == 302
    assert add_back["Location"] == _check_url(usd.pk, chk_pos.pk)
    entry = LedgerEntry.objects.filter(note="Phần hai").get()

    # Change with ?check= -> back to check; _addanother keeps ?check= while still off.
    chg_url = f"{ADMIN_LEDGER}{entry.pk}/change/?check={chk_pos.pk}"
    tok1 = change_token(owner, chg_url)
    chg_another = owner.post(
        chg_url,
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(usd.pk),
            "amount": "2.00",
            "category": str(income.pk),
            "occurred_on": "2026-12-20",
            "note": "Đổi ghi chú 1",
            "_addanother": "Save and add another",
            **tok1,
        },
    )
    assert chg_another.status_code == 302
    assert chg_another["Location"] == f"{ADMIN_LEDGER}add/?check={chk_pos.pk}"

    # Change with _addanother that makes the check agree -> plain add/.
    tok_match = change_token(owner, chg_url)
    chg_matched = owner.post(
        chg_url,
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(usd.pk),
            "amount": "11.34",
            "category": str(income.pk),
            "occurred_on": "2026-12-20",
            "note": "Sửa cho khớp",
            "_addanother": "Save and add another",
            **tok_match,
        },
    )
    assert chg_matched.status_code == 302
    assert chg_matched["Location"] == f"{ADMIN_LEDGER}add/"

    tok2 = change_token(owner, chg_url)
    chg_back = owner.post(
        chg_url,
        {
            "flow": LedgerFlow.INCOME,
            "wallet": str(usd.pk),
            "amount": "2.00",
            "category": str(income.pk),
            "occurred_on": "2026-12-20",
            "note": "Đổi ghi chú 2",
            **tok2,
        },
    )
    assert chg_back.status_code == 302
    assert chg_back["Location"] == _check_url(usd.pk, chk_pos.pk)

    # Delete with ?check= -> back to check.
    del_url = f"{ADMIN_LEDGER}{entry.pk}/delete/?check={chk_pos.pk}"
    del_back = owner.post(del_url, {"post": "yes", **delete_token(owner, del_url)})
    assert del_back.status_code == 302
    assert del_back["Location"] == _check_url(usd.pk, chk_pos.pk)
    assert not LedgerEntry.objects.filter(pk=entry.pk).exists()


def test_change_page_delete_link_and_stale_delete_keep_way_back_to_check(
    owner: Client, clock: FakeClock
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START, opening_balance="500000")
    cat = make_category("Chi thử")
    entry = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_25_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=cash.pk,
        category_id=cat.pk,
        amount="50000",
        occurred_on=date(2026, 12, 20),
        note="Khoản thử",
    )
    chk = services.create_wallet_check(
        cash.pk, mode=PRIVATE, now=DEC_25_NOON, balance="500000", checked_on=date(2026, 12, 25)
    )

    # Follow the real "Delete" link rendered on change/?check=<id> -> delete -> back to check.
    change_html = owner.get(f"{ADMIN_LEDGER}{entry.pk}/change/?check={chk.pk}").content.decode()
    delete_match = re.search(r'<a[^>]*href="([^"]+)"[^>]*class="deletelink"', change_html)
    assert delete_match is not None
    real_delete_url = delete_match.group(1).replace("&amp;", "&")
    assert real_delete_url == f"{ADMIN_LEDGER}{entry.pk}/delete/?check={chk.pk}"

    # Stale delete with extra params beside ?check= keeps ONLY check=<id>.
    noisy_url = f"{real_delete_url}&_popup=1&extra=foo"
    token = delete_token(owner, noisy_url)
    services.update_ledger_entry(
        entry.pk, mode=PRIVATE, now=DEC_25_NOON, changes={"note": "Sửa đồng bộ"}
    )
    stale = owner.post(noisy_url, {"post": "yes", **token})
    assert stale.status_code == 302
    assert stale["Location"] == f"{ADMIN_LEDGER}{entry.pk}/change/?check={chk.pk}"
    assert LedgerEntry.objects.filter(pk=entry.pk).exists()

    # Follow the change page's Delete link again and confirm -> returns to the check.
    retry_html = owner.get(stale["Location"]).content.decode()
    retry_match = re.search(r'<a[^>]*href="([^"]+)"[^>]*class="deletelink"', retry_html)
    assert retry_match is not None
    retry_delete_url = retry_match.group(1).replace("&amp;", "&")
    assert retry_delete_url == f"{ADMIN_LEDGER}{entry.pk}/delete/?check={chk.pk}"
    deleted = owner.post(retry_delete_url, {"post": "yes", **delete_token(owner, retry_delete_url)})
    assert deleted.status_code == 302
    assert deleted["Location"] == _check_url(cash.pk, chk.pk)
    assert not LedgerEntry.objects.filter(pk=entry.pk).exists()

    # Stale delete on another admin (CategoryAdmin) with ?_popup=1 redirects to plain change page.
    cat_del_url = f"/admin/finance/category/{cat.pk}/delete/?_popup=1"
    cat_token = delete_token(owner, cat_del_url)
    services.update_category(cat.pk, changes={"name": f"Chi đổi tên {MARK}"})
    cat_stale = owner.post(cat_del_url, {"post": "yes", **cat_token})
    assert cat_stale.status_code == 302
    assert cat_stale["Location"] == f"/admin/finance/category/{cat.pk}/change/"

    # Invalid/unknown ?check= must NOT be put on the change page's Delete link.
    other = services.create_ledger_entry(
        mode=PRIVATE,
        now=DEC_25_NOON,
        flow=LedgerFlow.EXPENSE,
        wallet_id=cash.pk,
        category_id=cat.pk,
        amount="10000",
        occurred_on=date(2026, 12, 20),
    )
    bad_html = owner.get(f"{ADMIN_LEDGER}{other.pk}/change/?check={new_id()}").content.decode()
    bad_match = re.search(r'<a[^>]*href="([^"]+)"[^>]*class="deletelink"', bad_html)
    assert bad_match is not None
    assert bad_match.group(1) == f"{ADMIN_LEDGER}{other.pk}/delete/"


def test_ledger_add_without_wallet_view_permission_ignores_check_query(
    owner: Client, clock: FakeClock
) -> None:
    cash = make_wallet("Tiền mặt", opened_on=START, opening_balance="500000")
    make_wallet("Ví phụ", opened_on=START, opening_balance="0")
    cat = make_category("Chi thử")
    chk_off = _make_later_day_check(cash, checked_on=date(2026, 12, 25), balance=463_000, seq=1)
    chk_ok = _make_later_day_check(cash, checked_on=date(2026, 12, 24), balance=500_000, seq=2)

    user = get_user_model().objects.get()
    user.is_superuser = False
    user.save(update_fields=["is_superuser"])
    user.user_permissions.add(Permission.objects.get(codename="add_ledgerentry"))

    # No prefill and no pv_difference field from an off check.
    add_page = owner.get(f"{ADMIN_LEDGER}add/?check={chk_off.pk}")
    assert add_page.status_code == 200
    assert not _has_difference_field(add_page.content.decode())
    form = add_page.context["adminform"].form
    assert "amount" not in form.initial
    assert "occurred_on" not in form.initial
    assert "wallet" not in form.initial

    # Saving against an off check without pv_difference also succeeds (no refusal).
    saved_off = owner.post(
        f"{ADMIN_LEDGER}add/?check={chk_off.pk}",
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "10000",
            "category": str(cat.pk),
            "occurred_on": "2026-12-25",
            "note": "Không có quyền xem ví (lệch)",
        },
    )
    assert saved_off.status_code == 302
    assert LedgerEntry.objects.filter(note="Không có quyền xem ví (lệch)").exists()

    # No refusal text from a matched check; entry saves normally.
    saved = owner.post(
        f"{ADMIN_LEDGER}add/?check={chk_ok.pk}",
        {
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(cash.pk),
            "amount": "15000",
            "category": str(cat.pk),
            "occurred_on": "2026-12-24",
            "note": "Không có quyền xem ví",
        },
    )
    assert saved.status_code == 302
    assert ALREADY_MATCHED_TEXT not in saved.content.decode()
    assert LedgerEntry.objects.filter(note="Không có quyền xem ví").exists()


def test_trashed_wallet_check_and_duplicate_entry_behave_like_unknown_ids(
    owner: Client, clock: FakeClock
) -> None:
    live = make_wallet("Ví sống", opened_on=START, opening_balance="500000")
    make_wallet("Ví phụ", opened_on=START, opening_balance="0")
    trashed = make_wallet("Ví rác", opened_on=START, opening_balance="500000")
    cat = make_category("Chi thử")
    book(live, cat, "20000", occurred_on=date(2026, 12, 1))
    book(live, cat, "20000", occurred_on=date(2026, 12, 1))
    trashed_chk = _make_later_day_check(trashed, checked_on=date(2026, 12, 25), balance=400_000)
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=DEC_25_NOON)
    trashed_e1 = receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=trashed,
        category=cat,
        amount=30_000,
        occurred_on=date(2026, 12, 5),
    )
    receive_ledger_entry(
        flow=LedgerFlow.EXPENSE,
        wallet=trashed,
        category=cat,
        amount=30_000,
        occurred_on=date(2026, 12, 5),
    )

    unknown = new_id()
    add_trashed = owner.get(f"{ADMIN_LEDGER}add/?check={trashed_chk.pk}")
    add_unknown = owner.get(f"{ADMIN_LEDGER}add/?check={unknown}")
    assert add_trashed.status_code == add_unknown.status_code == 200
    assert (
        add_trashed.context["adminform"].form.initial
        == add_unknown.context["adminform"].form.initial
    )
    assert "amount" not in add_trashed.context["adminform"].form.initial

    dup_trashed = owner.get(f"{ADMIN_DUPLICATES}?entry={trashed_e1.pk}")
    dup_unknown = owner.get(f"{ADMIN_DUPLICATES}?entry={unknown}")
    assert dup_trashed.status_code == dup_unknown.status_code == 200
    assert dup_trashed.content.decode().count("</section>") == 1
    assert dup_unknown.content.decode().count("</section>") == 1
    assert "20 000 VND" in dup_trashed.content.decode()
    assert "30 000 VND" not in dup_trashed.content.decode()


def test_bad_unknown_or_deleted_check_id_behaves_as_without_check(
    owner: Client, clock: FakeClock
) -> None:
    usd = make_wallet(
        "Ví USD",
        currency_id=currency_id("USD"),
        opened_on=START,
        opening_balance="100.00",
    )
    make_wallet("Ví phụ", opened_on=START, opening_balance="0")
    expense = make_category("Chi thử", flow=CategoryFlow.EXPENSE)

    # Bad, unknown, or deleted check id behaves as without it (add, change, delete).
    deleted_chk = services.create_wallet_check(
        usd.pk, mode=PRIVATE, now=DEC_25_NOON, balance="90.00", checked_on=date(2026, 12, 23)
    )
    services.delete_wallet_check(deleted_chk.pk, mode=PRIVATE)
    for bad in ("https://evil.example", "not-a-uuid", str(new_id()), str(deleted_chk.pk)):
        bad_add = owner.get(f"{ADMIN_LEDGER}add/?check={bad}")
        assert bad_add.status_code == 200
        assert not _has_difference_field(bad_add.content.decode())
        assert "amount" not in bad_add.context["adminform"].form.initial
        resp_add = owner.post(
            f"{ADMIN_LEDGER}add/?check={bad}",
            {
                "flow": LedgerFlow.EXPENSE,
                "wallet": str(usd.pk),
                "amount": "1.00",
                "category": str(expense.pk),
                "occurred_on": "2026-12-20",
                "note": f"Bad {bad[:8]}",
            },
        )
        assert resp_add.status_code == 302
        assert resp_add["Location"] == ADMIN_LEDGER
        created_e = LedgerEntry.objects.filter(note=f"Bad {bad[:8]}").get()
        bad_chg_url = f"{ADMIN_LEDGER}{created_e.pk}/change/?check={bad}"
        resp_chg = owner.post(
            bad_chg_url,
            {
                "flow": LedgerFlow.EXPENSE,
                "wallet": str(usd.pk),
                "amount": "1.00",
                "category": str(expense.pk),
                "occurred_on": "2026-12-20",
                "note": f"Edited {bad[:8]}",
                **change_token(owner, bad_chg_url),
            },
        )
        assert resp_chg.status_code == 302
        assert resp_chg["Location"] == ADMIN_LEDGER
        bad_del_url = f"{ADMIN_LEDGER}{created_e.pk}/delete/?check={bad}"
        resp_del = owner.post(bad_del_url, {"post": "yes", **delete_token(owner, bad_del_url)})
        assert resp_del.status_code == 302
        assert resp_del["Location"] == ADMIN_LEDGER


# --- Wallet list, export, and constant query counts ------------------------------------------


def test_wallet_list_three_texts_skips_before_start_and_export_column(
    owner: Client, clock: FakeClock
) -> None:
    w_match = make_wallet("Ví khớp", opened_on=START, opening_balance="100000")
    w_off_pos = make_wallet("Ví thừa", opened_on=START, opening_balance="100000")
    w_off_neg = make_wallet(
        "Ví thiếu USD",
        currency_id=currency_id("USD"),
        opened_on=START,
        opening_balance="100.00",
    )
    w_none = make_wallet("Ví mới", opened_on=date(2026, 12, 1), opening_balance="0")

    services.create_wallet_check(
        w_match.pk, mode=PRIVATE, now=DEC_25_NOON, balance="100000", checked_on=date(2026, 12, 25)
    )
    services.create_wallet_check(
        w_off_pos.pk, mode=PRIVATE, now=DEC_25_NOON, balance="150000", checked_on=date(2026, 12, 24)
    )
    services.create_wallet_check(
        w_off_neg.pk, mode=PRIVATE, now=DEC_25_NOON, balance="87.66", checked_on=date(2026, 12, 23)
    )
    # before_start check on w_none is skipped -> still reads "Đối chiếu" and export is empty.
    services.create_wallet_check(
        w_none.pk, mode=PRIVATE, now=DEC_25_NOON, balance="0", checked_on=date(2026, 12, 2)
    )
    services.update_wallet(
        w_none.pk, mode=PRIVATE, now=DEC_25_NOON, changes={"opened_on": date(2026, 12, 5)}
    )

    wallet_list = owner.get(ADMIN_WALLETS).content.decode()
    assert f'<a href="{_checks_url(w_match.pk)}">Khớp đến 25/12/2026</a>' in wallet_list
    assert f'<a href="{_checks_url(w_off_pos.pk)}">Lệch 50 000 VND (24/12/2026)</a>' in wallet_list
    # Negative difference shows WITHOUT a minus sign in the wallet list.
    assert f'<a href="{_checks_url(w_off_neg.pk)}">Lệch 12.34 USD (23/12/2026)</a>' in wallet_list
    assert "Lệch -12.34 USD" not in wallet_list
    assert f'<a href="{_checks_url(w_none.pk)}">Đối chiếu</a>' in wallet_list

    # Export column "Đối chiếu gần nhất" after "Số dư", with difference sign.
    assert exports.COLUMNS.index("Đối chiếu gần nhất") == exports.COLUMNS.index("Số dư") + 1
    export_resp = owner.get("/api/export/wallets")
    assert export_resp.status_code == 200
    md = export_resp.content.decode()
    assert "| Số dư | Đối chiếu gần nhất |" in md
    assert "Khớp 2026-12-25" in md
    assert "Lệch 50000 VND 2026-12-24" in md
    assert "Lệch -12.34 USD 2026-12-23" in md
    # w_none row has empty check cell.
    rows_by_name = {
        row.cells[0]: row.cells[exports.COLUMNS.index("Đối chiếu gần nhất")]
        for row in exports.wallet_rows(mode=PUBLIC)
    }
    assert rows_by_name[f"Ví mới {MARK}"] == ""
    assert rows_by_name[f"Ví khớp {MARK}"] == "Khớp 2026-12-25"
    assert rows_by_name[f"Ví thừa {MARK}"] == "Lệch 50000 VND 2026-12-24"
    assert rows_by_name[f"Ví thiếu USD {MARK}"] == "Lệch -12.34 USD 2026-12-23"


def test_query_count_stays_constant_between_2_and_20_wallets_checks_and_entries(
    owner: Client, clock: FakeClock
) -> None:
    cat = make_category()
    wallets = [
        make_wallet(f"Ví {i:02d}", opened_on=START, opening_balance="1000000") for i in range(2)
    ]
    for w in wallets:
        book(w, cat, "10000", occurred_on=date(2026, 12, 1))
        book(w, cat, "20000", occurred_on=date(2026, 12, 2))
        services.create_wallet_check(
            w.pk, mode=PRIVATE, now=DEC_25_NOON, balance="990000", checked_on=date(2026, 12, 1)
        )
        services.create_wallet_check(
            w.pk, mode=PRIVATE, now=DEC_25_NOON, balance="960000", checked_on=date(2026, 12, 2)
        )
    target = wallets[0]
    target_check = WalletCheck.objects.filter(wallet=target).order_by("-checked_on", "-pk")[0]

    # Warm up session/permissions.
    owner.get(ADMIN_WALLETS)
    owner.get(_checks_url(target.pk))
    owner.get(_check_url(target.pk, target_check.pk))
    list(exports.wallet_rows(mode=PUBLIC))

    with CaptureQueriesContext(connection) as list_2:
        assert owner.get(ADMIN_WALLETS).status_code == 200
    with CaptureQueriesContext(connection) as page_2:
        assert owner.get(_checks_url(target.pk)).status_code == 200
    with CaptureQueriesContext(connection) as detail_2:
        assert owner.get(_check_url(target.pk, target_check.pk)).status_code == 200
    with CaptureQueriesContext(connection) as export_2:
        assert len(list(exports.wallet_rows(mode=PUBLIC))) == 2

    # Grow to 20 wallets, 20 checks on target (and on new wallets), and 20 entries on target.
    for i in range(2, 20):
        w = make_wallet(f"Ví {i:02d}", opened_on=START, opening_balance="1000000")
        book(w, cat, "10000", occurred_on=date(2026, 12, 1))
        services.create_wallet_check(
            w.pk, mode=PRIVATE, now=DEC_25_NOON, balance="980000", checked_on=date(2026, 12, 2)
        )
    for i in range(2, 20):
        book(target, cat, str(1000 + i * 100), occurred_on=date(2026, 12, 2))
        services.create_wallet_check(
            target.pk,
            mode=PRIVATE,
            now=DEC_25_NOON,
            balance="500000",
            checked_on=date(2026, 11, 1) + timedelta(days=i),
        )

    with CaptureQueriesContext(connection) as list_20:
        assert owner.get(ADMIN_WALLETS).status_code == 200
    with CaptureQueriesContext(connection) as page_20:
        assert owner.get(_checks_url(target.pk)).status_code == 200
    with CaptureQueriesContext(connection) as detail_20:
        assert owner.get(_check_url(target.pk, target_check.pk)).status_code == 200
    with CaptureQueriesContext(connection) as export_20:
        assert len(list(exports.wallet_rows(mode=PUBLIC))) == 20

    assert len(list_20) == len(list_2)
    assert len(page_20) == len(page_2)
    assert len(detail_20) == len(detail_2)
    assert len(export_20) == len(export_2)
