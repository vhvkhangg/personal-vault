"""HTTP tests for bank mail pages ('Cần xem lại', 'Thư ngân hàng', 'Sửa rồi ghi'),
ledger/wallet mail UI, permissions, XSS/URL safety, and `/api/bank-mail`."""

from __future__ import annotations

import html as html_lib
import json
import re
from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from urllib.parse import quote

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.test import Client
from django.utils.html import escape

from apps.finance import mails as mail_reads
from apps.finance import services
from apps.finance.adapters import RawMail
from apps.finance.models import (
    LEDGER_AMOUNT_MESSAGE,
    MAIL_TAILS_MESSAGE,
    WALLET_CLOSED_MESSAGE,
    BankMail,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    MailState,
    RepeatUnit,
)
from apps.finance.tests.factories import (
    PUBLIC,
    currency_id,
    make_category,
    make_wallet,
)
from apps.finance.tests.mail_samples import (
    advertising_mail,
    mb_card_mail,
    mb_transfer_mail,
    momo_mail,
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

START = date(2025, 1, 1)
DEC_25 = date(2026, 12, 25)
MAILBOX = "a" * 64
ADMIN_LEDGER = "/admin/finance/ledgerentry/"
ADMIN_REVIEW = "/admin/finance/ledgerentry/review/"
ADMIN_REVIEW_MAILS = "/admin/finance/ledgerentry/review/mails/"
ADMIN_REVIEW_TAIL = "/admin/finance/ledgerentry/review/mails/tail/"
ADMIN_MAIL = "/admin/finance/ledgerentry/mail/"
ADMIN_WALLETS = "/admin/finance/wallet/"
API_BANK_MAIL = "/api/bank-mail"
JSON = "application/json"


def _at(day: date, hour: int = 2, minute: int = 0) -> datetime:
    return datetime(day.year, day.month, day.day, hour, minute, tzinfo=UTC)


@pytest.fixture(autouse=True)
def frozen_clock() -> Iterator[_FakeClock]:
    clock = _FakeClock(_at(DEC_25, hour=10))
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


def _form_by_action(page_html: str, action: str) -> str:
    for form in _forms(page_html):
        match = re.search(r'<form\b[^>]*action="([^"]*)"', form, re.IGNORECASE)
        if match is not None and html_lib.unescape(match.group(1)) == action:
            return form
    raise AssertionError(f"missing form with action {action!r}")


def _hidden_fields(form_html: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for match in re.finditer(
        r'<input\b[^>]*type="hidden"[^>]*name="([^"]+)"[^>]*value="([^"]*)"',
        form_html,
        re.IGNORECASE,
    ):
        found[match.group(1)] = html_lib.unescape(match.group(2))
    return found


def _input_tag(html_text: str, name: str) -> str:
    match = re.search(rf'<input\b[^>]*name="{re.escape(name)}"[^>]*>', html_text, re.IGNORECASE)
    assert match is not None, f"missing input {name!r}"
    return match.group(0)


def _input_value(html_text: str, name: str) -> str:
    tag = _input_tag(html_text, name)
    match = re.search(r'value="([^"]*)"', tag, re.IGNORECASE)
    return html_lib.unescape(match.group(1)) if match is not None else ""


def _is_checked(html_text: str, name: str) -> bool:
    tag = _input_tag(html_text, name)
    return bool(re.search(r"\bchecked\b", tag, re.IGNORECASE))


def _selected_value(html_text: str, name: str) -> str:
    match = re.search(
        rf'<select\b[^>]*name="{re.escape(name)}"[^>]*>(.*?)</select>',
        html_text,
        re.DOTALL | re.IGNORECASE,
    )
    assert match is not None, f"missing select {name!r}"
    selected = re.search(
        r'<option\b[^>]*value="([^"]*)"[^>]*\bselected\b|<option\b[^>]*\bselected\b[^>]*value="([^"]*)"',
        match.group(1),
        re.IGNORECASE,
    )
    if selected is None:
        return ""
    return html_lib.unescape(
        selected.group(1) if selected.group(1) is not None else selected.group(2)
    )


def _link_with_text(page_html: str, text: str) -> str:
    match = re.search(
        rf'<a\b[^>]*href="([^"]+)"[^>]*>{re.escape(text)}</a>',
        page_html,
        re.IGNORECASE,
    )
    assert match is not None, f"missing link {text!r}"
    return html_lib.unescape(match.group(1))


def _take(raws: list[RawMail], *, now: datetime | None = None) -> services.TakenMails:
    return services.take_mails(raws, mailbox=MAILBOX, now=now or vault.clock.now())


# --- Walk-throughs 9-14 through the pages with take_mails ---------------------------------


def test_walkthroughs_9_to_14_through_pages(owner: Client, frozen_clock: _FakeClock) -> None:
    bank = make_wallet("Ngân hàng A", opened_on=START, opening_balance="10000000")
    momo = make_wallet("MoMo", opened_on=START, opening_balance="500000", mail_tails="momo")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    coffee = make_category("Cà phê", flow=CategoryFlow.EXPENSE, parent_id=food.pk)

    # Walk-through 9: first coffee by card, unknown tail 4321 -> answer tail -> enter with tick.
    _take(
        [
            RawMail(
                "wt9coffee1",
                _at(DEC_25, 1, 30),
                mb_card_mail(
                    occurred="2026-12-25 08:30:00",
                    amount="-45,000 VND",
                    payee="HIGHLANDS COFFEE",
                    card="400000....4321",
                ),
            )
        ]
    )
    m9 = BankMail.objects.get(message_id="wt9coffee1")

    # Home box and ledger button count the waiting mail.
    assert "1 khoản cần xem lại." in owner.get("/admin/").content.decode()
    ledger_list = owner.get(ADMIN_LEDGER).content.decode()
    assert _link_with_text(ledger_list, "Cần xem lại (1)") == ADMIN_REVIEW
    assert _link_with_text(ledger_list, "Thư ngân hàng") == ADMIN_MAIL

    # Review page asks once for tail 4321, hides empty repeats section, links Gmail with help text.
    page = owner.get(ADMIN_REVIEW).content.decode()
    assert "Khoản đến hạn" not in page
    assert "Từ thư ngân hàng" in page
    assert "Số cuối 4321 (thẻ MB) là ví nào?" in page
    assert "Chọn ví cho số cuối 4321 ở trên trước." in page
    assert "https://mail.google.com/mail/#all/wt9coffee1" in page
    assert 'target="_blank"' in page
    assert 'rel="noopener noreferrer"' in page
    assert "Không thấy thư? Tìm trong Gmail theo ngày và nơi nhận." in page
    assert "ledger-review.js" in page

    # Answer tail question -> adds 4321 to bank's mail_tails.
    tail_resp = owner.post(
        ADMIN_REVIEW_TAIL,
        {"tail": "4321", "tail_wallet_4321": str(bank.pk)},
        follow=True,
    )
    assert tail_resp.status_code == 200
    bank.refresh_from_db()
    assert bank.mail_tails == "4321"
    page_after_tail = tail_resp.content.decode()
    assert "Số cuối 4321 (thẻ MB) là ví nào?" not in page_after_tail
    assert not _is_checked(page_after_tail, f"pick_{m9.pk}")
    assert _is_checked(page_after_tail, f"remember_{m9.pk}")
    assert _input_value(page_after_tail, f"amount_{m9.pk}") == "45000"
    assert "Chi · Ăn uống mẫu \u203a Cà phê mẫu" in page_after_tail

    batch_form = _form_by_action(page_after_tail, ADMIN_REVIEW_MAILS)
    hidden = _hidden_fields(batch_form)
    entered = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m9.pk}": "1",
            f"state_{m9.pk}": hidden[f"state_{m9.pk}"],
            f"amount_{m9.pk}": "45000",
            f"target_{m9.pk}": f"c:{coffee.pk}",
            f"remember_{m9.pk}": "1",
        },
        follow=True,
    )
    assert entered.status_code == 200
    assert "Đã ghi 1 khoản." in entered.content.decode()
    assert "Không có khoản nào cần xem lại." in entered.content.decode()

    entry9 = LedgerEntry.objects.get(mail=m9)
    assert (entry9.flow, entry9.wallet_id, entry9.category_id, entry9.amount, entry9.remember) == (
        LedgerFlow.EXPENSE,
        bank.pk,
        coffee.pk,
        45_000,
        True,
    )
    assert entry9.source == LedgerSource.MAIL

    # Ledger change page shows "Nguồn: thư MB ngày 25/12/2026" and "Lần sau tự ghi".
    entry_change = owner.get(f"{ADMIN_LEDGER}{entry9.pk}/change/").content.decode()
    assert "thư MB ngày 25/12/2026" in entry_change
    assert "Lần sau tự ghi" in entry_change or "lần sau tự ghi" in entry_change.lower()
    assert _is_checked(entry_change, "remember")

    # Walk-through 10: second coffee auto-enters within take_mails; nothing waits.
    res10 = _take(
        [
            RawMail(
                "wt10coffee2",
                _at(DEC_25, 2, 0),
                mb_card_mail(
                    occurred="2026-12-25 09:00:00",
                    amount="-45,000 VND",
                    payee="HIGHLANDS COFFEE",
                    card="400000....4321",
                ),
            )
        ]
    )
    assert res10 == services.TakenMails(entered=1, waiting=0)
    assert "Không có khoản nào cần xem lại." in owner.get(ADMIN_REVIEW).content.decode()

    # Walk-through 11: transfer to a friend -> tick starts off, leave empty -> asks again next time.
    services.update_wallet(
        bank.pk, mode=PUBLIC, now=vault.clock.now(), changes={"mail_tails": "4321, 6789"}
    )
    _take(
        [
            RawMail(
                "wt11tr1",
                _at(DEC_25, 3, 0),
                mb_transfer_mail(
                    occurred="25-12-2026 10:00:00",
                    amount="(VND) 150,000.00",
                    payee="NGUYEN VAN A - 0000111122",
                    content="chuyen tien an trua",
                    reference="FTWT11A",
                    account="MB - 0000996789 (VND)",
                ),
            )
        ]
    )
    m11 = BankMail.objects.get(message_id="wt11tr1")
    page11 = owner.get(ADMIN_REVIEW).content.decode()
    assert "NGUYEN VAN A · chuyen tien an trua" in page11
    assert not _is_checked(page11, f"remember_{m11.pk}")
    h11 = _hidden_fields(_form_by_action(page11, ADMIN_REVIEW_MAILS))
    owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m11.pk}": "1",
            f"state_{m11.pk}": h11[f"state_{m11.pk}"],
            f"amount_{m11.pk}": "150000",
            f"target_{m11.pk}": f"c:{food.pk}",
        },
        follow=True,
    )
    assert LedgerEntry.objects.get(mail=m11).remember is False

    # Next transfer to same friend waits again with last choice filled in, tick still off.
    res11b = _take(
        [
            RawMail(
                "wt11tr2",
                _at(DEC_25, 4, 0),
                mb_transfer_mail(
                    occurred="25-12-2026 11:00:00",
                    amount="(VND) 80,000.00",
                    payee="NGUYEN VAN A - 0000111122",
                    content="tra tien cafe",
                    reference="FTWT11B",
                    account="MB - 0000996789 (VND)",
                ),
            )
        ]
    )
    assert res11b == services.TakenMails(entered=0, waiting=1)
    m11b = BankMail.objects.get(message_id="wt11tr2")
    page11b = owner.get(ADMIN_REVIEW).content.decode()
    assert _selected_value(page11b, f"target_{m11b.pk}") == f"c:{food.pk}"
    assert not _is_checked(page11b, f"pick_{m11b.pk}")
    assert not _is_checked(page11b, f"remember_{m11b.pk}")

    # Walk-through 12: topping up MoMo -> "Chuyển đến: MoMo" with tick -> auto-enters as transfer.
    _take(
        [
            RawMail(
                "wt12top1",
                _at(DEC_25, 5, 0),
                mb_transfer_mail(
                    occurred="25-12-2026 12:00:00",
                    amount="(VND) 500,000.00",
                    payee="NAP VI MOMO - 0000888888",
                    content="nap vi",
                    reference="FTWT12A",
                    account="MB - 0000996789 (VND)",
                ),
            )
        ]
    )
    m12 = BankMail.objects.get(message_id="wt12top1")
    page12 = owner.get(ADMIN_REVIEW).content.decode()
    assert "Chuyển đến: MoMo mẫu" in page12
    h12 = _hidden_fields(_form_by_action(page12, ADMIN_REVIEW_MAILS))
    owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m12.pk}": "1",
            f"state_{m12.pk}": h12[f"state_{m12.pk}"],
            f"amount_{m12.pk}": "500000",
            f"target_{m12.pk}": f"w:{momo.pk}",
            f"remember_{m12.pk}": "1",
        },
        follow=True,
    )
    res12b = _take(
        [
            RawMail(
                "wt12top2",
                _at(DEC_25, 6, 0),
                mb_transfer_mail(
                    occurred="25-12-2026 13:00:00",
                    amount="(VND) 300,000.00",
                    payee="NAP VI MOMO - 0000888888",
                    content="nap vi lan 2",
                    reference="FTWT12B",
                    account="MB - 0000996789 (VND)",
                ),
            )
        ]
    )
    assert res12b == services.TakenMails(entered=1, waiting=0)
    entry12b = LedgerEntry.objects.get(mail__message_id="wt12top2")
    assert (entry12b.flow, entry12b.wallet_id, entry12b.to_wallet_id, entry12b.amount) == (
        LedgerFlow.TRANSFER,
        bank.pk,
        momo.pk,
        300_000,
    )

    # Walk-through 13: foreign shop -> first teaches estimate -> second prefilled -> enters 314600.
    _take(
        [
            RawMail(
                "wt13usd1",
                _at(DEC_25, 7, 0),
                mb_card_mail(
                    occurred="2026-12-25 14:00:00",
                    amount="-12.34 USD",
                    payee="ABROAD SHOP",
                    card="400000....4321",
                ),
            )
        ]
    )
    m13a = BankMail.objects.get(message_id="wt13usd1")
    page13a = owner.get(ADMIN_REVIEW).content.decode()
    assert "12.34 USD" in page13a
    assert "Nhập số tiền ngân hàng đã trừ." in page13a
    assert _input_value(page13a, f"amount_{m13a.pk}") == ""
    h13a = _hidden_fields(_form_by_action(page13a, ADMIN_REVIEW_MAILS))
    owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m13a.pk}": "1",
            f"state_{m13a.pk}": h13a[f"state_{m13a.pk}"],
            f"amount_{m13a.pk}": "315000",
            f"target_{m13a.pk}": f"c:{food.pk}",
            f"remember_{m13a.pk}": "1",
        },
        follow=True,
    )
    _take(
        [
            RawMail(
                "wt13usd2",
                _at(DEC_25, 8, 0),
                mb_card_mail(
                    occurred="2026-12-25 15:00:00",
                    amount="-12.34 USD",
                    payee="ABROAD SHOP",
                    card="400000....4321",
                ),
            )
        ]
    )
    m13b = BankMail.objects.get(message_id="wt13usd2")
    page13b = owner.get(ADMIN_REVIEW).content.decode()
    assert "12.34 USD" in page13b
    assert "Ước tính từ lần trước: sửa theo số ngân hàng đã trừ." in page13b
    assert _input_value(page13b, f"amount_{m13b.pk}") == "315000"
    h13b = _hidden_fields(_form_by_action(page13b, ADMIN_REVIEW_MAILS))
    owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m13b.pk}": "1",
            f"state_{m13b.pk}": h13b[f"state_{m13b.pk}"],
            f"amount_{m13b.pk}": "314600",
            f"target_{m13b.pk}": f"c:{food.pk}",
            f"remember_{m13b.pk}": "1",
        },
        follow=True,
    )
    assert LedgerEntry.objects.get(mail=m13b).amount == 314_600

    # Walk-through 14: "Bỏ qua" on m11b -> does not come back, appears in Thư ngân hàng.
    skip_action = f"{ADMIN_REVIEW_MAILS}{m11b.pk}/skip/"
    page14 = owner.get(ADMIN_REVIEW).content.decode()
    h14 = _hidden_fields(_form_by_action(page14, ADMIN_REVIEW_MAILS))
    skipped = owner.post(skip_action, {f"state_{m11b.pk}": h14[f"state_{m11b.pk}"]}, follow=True)
    assert skipped.status_code == 200
    assert "Đã bỏ qua thư này." in skipped.content.decode()
    assert "Không có khoản nào cần xem lại." in skipped.content.decode()

    mail_page = owner.get(ADMIN_MAIL).content.decode()
    assert "NGUYEN VAN A" in mail_page
    reopen_action = f"{ADMIN_MAIL}{m11b.pk}/reopen/"
    reopen_hidden = _hidden_fields(_form_by_action(mail_page, reopen_action))
    reopened = owner.post(reopen_action, reopen_hidden, follow=True)
    assert reopened.redirect_chain[-1][0] == ADMIN_REVIEW
    assert "NGUYEN VAN A" in reopened.content.decode()


# --- Every WaitingReason text & remember tick rules ---------------------------------------


def test_every_waiting_reason_text_and_momo_transfer_tick(owner: Client) -> None:
    make_wallet(
        "MB chính", now=vault.clock.now(), opened_on=date(2026, 12, 20), mail_tails="4321, 6789"
    )
    bank_b = make_wallet("MB phụ", opened_on=START, mail_tails="5555")
    make_wallet("MB cùng số", opened_on=START, mail_tails="5555")
    closed = make_wallet("Ví đóng", opened_on=START, mail_tails="7777")
    services.update_wallet(closed.pk, mode=PUBLIC, now=vault.clock.now(), changes={"closed": True})
    make_wallet("MoMo", opened_on=START, mail_tails="momo")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    _take(
        [
            # 1. check_failed
            RawMail(
                "rcheckfail",
                _at(DEC_25, 1, 0),
                mb_card_mail(
                    occurred="2026-12-25 08:00:00",
                    payee="BAD AUTH SHOP",
                    card="400000....4321",
                    auth_results="mx.google.com; dmarc=fail header.from=mbbank.com.vn",
                ),
            ),
            # 2. not_read
            RawMail(
                "rnotread",
                _at(DEC_25, 1, 5),
                mb_card_mail(occurred="bad-date", payee="UNREAD", card="400000....4321"),
            ),
            # 3. announced_before (same reference pair)
            RawMail(
                "rdup1",
                _at(DEC_25, 1, 10),
                mb_transfer_mail(
                    occurred="25-12-2026 08:10:00",
                    reference="REF-DUP-1",
                    account="MB - 0000996789 (VND)",
                ),
            ),
            RawMail(
                "rdup2",
                _at(DEC_25, 1, 15),
                mb_transfer_mail(
                    occurred="25-12-2026 08:10:00",
                    reference="REF-DUP-1",
                    account="MB - 0000996789 (VND)",
                ),
            ),
            # 4. momo_other_source
            RawMail(
                "rmomoother",
                _at(DEC_25, 1, 20),
                momo_mail(
                    occurred="2026-12-25 08:20:00",
                    amount="65.000",
                    payee="Shop MoMo Nguồn Khác",
                    reference="MOMOOTHER1",
                    paid_from="MB Bank",
                ),
            ),
            # 5. unknown_tail
            RawMail(
                "runknown",
                _at(DEC_25, 1, 25),
                mb_card_mail(
                    occurred="2026-12-25 08:25:00",
                    payee="UNKNOWN TAIL SHOP",
                    card="400000....9999",
                ),
            ),
            # 6. shared_tail
            RawMail(
                "rshared",
                _at(DEC_25, 1, 30),
                mb_card_mail(
                    occurred="2026-12-25 08:30:00",
                    payee="SHARED TAIL SHOP",
                    card="400000....5555",
                ),
            ),
            # 7. closed_wallet
            RawMail(
                "rclosed",
                _at(DEC_25, 1, 35),
                mb_card_mail(
                    occurred="2026-12-25 08:35:00",
                    payee="CLOSED WALLET SHOP",
                    card="400000....7777",
                ),
            ),
            # 8. before_wallet_start (bank opened 2026-12-20)
            RawMail(
                "rbefore",
                _at(DEC_25, 1, 40),
                mb_card_mail(
                    occurred="2026-12-10 08:40:00",
                    payee="EARLY SHOP",
                    card="400000....4321",
                ),
            ),
            # 9. foreign_amount (empty estimate)
            RawMail(
                "rforeign",
                _at(DEC_25, 1, 45),
                mb_card_mail(
                    occurred="2026-12-25 08:45:00",
                    amount="-12.34 USD",
                    payee="FOREIGN EMPTY",
                    card="400000....4321",
                ),
            ),
            # 10. MoMo "Chuyển tiền" (tick starts off) & normal MoMo shop (tick starts on)
            RawMail(
                "rmomotr",
                _at(DEC_25, 1, 50),
                momo_mail(
                    occurred="2026-12-25 08:50:00",
                    amount="50.000",
                    payee="Chuyển tiền đến bạn",
                    reference="MOMOTR1",
                    paid_from="Ví MoMo",
                ),
            ),
            RawMail(
                "rmomoshop",
                _at(DEC_25, 1, 55),
                momo_mail(
                    occurred="2026-12-25 08:55:00",
                    amount="30.000",
                    payee="Tiệm bánh MoMo",
                    reference="MOMOSHOP1",
                    paid_from="Ví MoMo",
                ),
            ),
        ]
    )

    page = owner.get(ADMIN_REVIEW).content.decode()
    assert "Không chắc thư này do ngân hàng gửi. Mở thư kiểm tra trước khi ghi." in page
    assert (
        "App không đọc được thư này. Bấm “Mở thư”, rồi “Sửa rồi ghi” để tự điền, hoặc “Bỏ qua”."
        in page
    )
    assert "Có thể khoản này đã được báo ở thư ngày 25/12/2026. Trùng thì bấm “Bỏ qua”." in page
    assert (
        "Trả bằng “MB Bank”, không phải Ví MoMo: chọn ví. "
        "MB cũng báo khoản này thì chỉ ghi một thư." in page
    )
    assert "Chọn ví cho số cuối 9999 ở trên trước." in page
    assert "Hai ví cùng số cuối này: chọn ví." in page
    assert escape(WALLET_CLOSED_MESSAGE) in page
    assert (
        "Trước ngày bắt đầu của ví: số dư đầu có thể đã tính khoản này. Đúng vậy thì bấm “Bỏ qua”."
        in page
    )
    assert "Nhập số tiền ngân hàng đã trừ." in page

    m_momo_tr = BankMail.objects.get(message_id="rmomotr")
    m_momo_shop = BankMail.objects.get(message_id="rmomoshop")
    m_card = BankMail.objects.get(message_id="rbefore")
    m_transfer = BankMail.objects.get(message_id="rdup1")
    m_checkfail = BankMail.objects.get(message_id="rcheckfail")
    m_shared = BankMail.objects.get(message_id="rshared")
    m_momo_other = BankMail.objects.get(message_id="rmomoother")

    # Remember defaults: on for card/MoMo shop, off for transfer, hidden when mail cannot teach.
    assert _is_checked(page, f"remember_{m_card.pk}")
    assert _is_checked(page, f"remember_{m_momo_shop.pk}")
    assert not _is_checked(page, f"remember_{m_transfer.pk}")
    assert f'name="remember_{m_momo_tr.pk}"' not in page
    assert f'name="remember_{m_checkfail.pk}"' not in page
    # Wallet-list rows have wallet_<id> and NO amount_<id> box.
    assert f'name="wallet_{m_shared.pk}"' in page
    assert f'name="amount_{m_shared.pk}"' not in page
    assert f'name="wallet_{m_momo_other.pk}"' in page
    assert f'name="amount_{m_momo_other.pk}"' not in page
    # Closed wallet tail is NOT asked as an unknown tail.
    assert "Số cuối 7777" not in page
    # Enter via bank_b on shared tail works.
    h = _hidden_fields(_form_by_action(page, ADMIN_REVIEW_MAILS))
    ok = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m_shared.pk}": "1",
            f"state_{m_shared.pk}": h[f"state_{m_shared.pk}"],
            f"wallet_{m_shared.pk}": str(bank_b.pk),
            f"target_{m_shared.pk}": f"c:{food.pk}",
        },
        follow=True,
    )
    assert "Đã ghi 1 khoản." in ok.content.decode()
    assert LedgerEntry.objects.get(mail=m_shared).wallet_id == bank_b.pk


# --- Batch selection, partial refusal, savepoints, budget notices, stale, missing/doubled ---


def test_batch_pick_only_ticked_three_of_one_shop_bad_amount_and_budget_once(
    owner: Client,
) -> None:
    make_wallet("MB", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    coffee = make_category("Cà phê", flow=CategoryFlow.EXPENSE, parent_id=food.pk)
    services.set_budgets(
        mode=PUBLIC,
        now=vault.clock.now(),
        month=date(2026, 12, 1),
        currency_id=currency_id("VND"),
        amounts={food.pk: "100000", coffee.pk: "50000"},
        only_this_month=False,
    )

    # 1. One row ticked beside two filled in -> only the ticked one is entered.
    _take(
        [
            RawMail("b1", _at(DEC_25, 1, 0), mb_card_mail(payee="SHOP ONE", amount="-30,000 VND")),
            RawMail("b2", _at(DEC_25, 1, 5), mb_card_mail(payee="SHOP TWO", amount="-35,000 VND")),
            RawMail(
                "b3", _at(DEC_25, 1, 10), mb_card_mail(payee="SHOP THREE", amount="-40,000 VND")
            ),
        ]
    )
    m1, m2, m3 = (BankMail.objects.get(message_id=mid) for mid in ("b1", "b2", "b3"))
    page = owner.get(ADMIN_REVIEW).content.decode()
    h = _hidden_fields(_form_by_action(page, ADMIN_REVIEW_MAILS))

    # No row picked -> spec warning, nothing entered.
    none_picked = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"state_{m1.pk}": h[f"state_{m1.pk}"],
            f"amount_{m1.pk}": "30000",
            f"target_{m1.pk}": f"c:{coffee.pk}",
        },
        follow=True,
    )
    assert "Chọn “Ghi” ở các dòng muốn ghi trước." in none_picked.content.decode()
    assert LedgerEntry.objects.count() == 0

    # Tick only m1 while sending filled values for m2 and m3 too (as a browser without JS does).
    one_resp = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m1.pk}": "1",
            f"state_{m1.pk}": h[f"state_{m1.pk}"],
            f"amount_{m1.pk}": "30000",
            f"target_{m1.pk}": f"c:{coffee.pk}",
            # No remember_m1 -> remember=False!
            f"state_{m2.pk}": h[f"state_{m2.pk}"],
            f"amount_{m2.pk}": "35000",
            f"target_{m2.pk}": f"c:{coffee.pk}",
            f"remember_{m2.pk}": "1",
            f"state_{m3.pk}": h[f"state_{m3.pk}"],
            f"amount_{m3.pk}": "40000",
            f"target_{m3.pk}": f"c:{coffee.pk}",
            f"remember_{m3.pk}": "1",
        },
        follow=True,
    )
    assert "Đã ghi 1 khoản." in one_resp.content.decode()
    assert LedgerEntry.objects.filter(mail=m1).exists()
    assert LedgerEntry.objects.get(mail=m1).remember is False
    assert not LedgerEntry.objects.filter(mail=m2).exists()
    assert not LedgerEntry.objects.filter(mail=m3).exists()

    # 2. Three rows of ONE new shop ticked together: all enter, budget notice ONCE per category.
    _take(
        [
            RawMail(
                "same1", _at(DEC_25, 2, 0), mb_card_mail(payee="NEW CAFE", amount="-30,000 VND")
            ),
            RawMail(
                "same2", _at(DEC_25, 2, 5), mb_card_mail(payee="NEW CAFE", amount="-30,000 VND")
            ),
            RawMail(
                "same3", _at(DEC_25, 2, 10), mb_card_mail(payee="NEW CAFE", amount="-30,000 VND")
            ),
        ]
    )
    s1, s2, s3 = (BankMail.objects.get(message_id=mid) for mid in ("same1", "same2", "same3"))
    page2 = owner.get(ADMIN_REVIEW).content.decode()
    h2 = _hidden_fields(_form_by_action(page2, ADMIN_REVIEW_MAILS))
    three_post: dict[str, str] = {}
    for m in (s1, s2, s3):
        three_post[f"pick_{m.pk}"] = "1"
        three_post[f"state_{m.pk}"] = h2[f"state_{m.pk}"]
        three_post[f"amount_{m.pk}"] = "30000"
        three_post[f"target_{m.pk}"] = f"c:{coffee.pk}"
        three_post[f"remember_{m.pk}"] = "1"
    three_resp = owner.post(ADMIN_REVIEW_MAILS, three_post, follow=True)
    three_html = three_resp.content.decode()
    assert "Đã ghi 3 khoản." in three_html
    assert LedgerEntry.objects.filter(mail__in=(s1, s2, s3)).count() == 3
    # Budget notice appears ONCE for Cà phê and ONCE for Ăn uống (not three times each!).
    assert three_html.count("Cà phê mẫu tháng 12/2026:") == 1
    assert three_html.count("Ăn uống mẫu tháng 12/2026:") == 1

    # 3. Bad amount in one of three rows: two enter, one stays with typed bad amount, tick & reason.
    _take(
        [
            RawMail("bad1", _at(DEC_25, 3, 0), mb_card_mail(payee="GOOD A", amount="-10,000 VND")),
            RawMail("bad2", _at(DEC_25, 3, 5), mb_card_mail(payee="BAD B", amount="-15,000 VND")),
            RawMail("bad3", _at(DEC_25, 3, 10), mb_card_mail(payee="GOOD C", amount="-20,000 VND")),
        ]
    )
    g1, bad_m, g3 = (BankMail.objects.get(message_id=mid) for mid in ("bad1", "bad2", "bad3"))
    page3 = owner.get(ADMIN_REVIEW).content.decode()
    h3 = _hidden_fields(_form_by_action(page3, ADMIN_REVIEW_MAILS))
    partial_resp = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{g1.pk}": "1",
            f"state_{g1.pk}": h3[f"state_{g1.pk}"],
            f"amount_{g1.pk}": "10000",
            f"target_{g1.pk}": f"c:{food.pk}",
            f"pick_{bad_m.pk}": "1",
            f"state_{bad_m.pk}": h3[f"state_{bad_m.pk}"],
            f"amount_{bad_m.pk}": "15.5",
            f"target_{bad_m.pk}": f"c:{food.pk}",
            f"remember_{bad_m.pk}": "1",
            f"pick_{g3.pk}": "1",
            f"state_{g3.pk}": h3[f"state_{g3.pk}"],
            f"amount_{g3.pk}": "20000",
            f"target_{g3.pk}": f"c:{food.pk}",
        },
    )
    assert partial_resp.status_code == 200
    partial_html = partial_resp.content.decode()
    assert "Đã ghi 2 khoản. 1 dòng chưa ghi được: xem lý do ở dòng đó." in partial_html
    assert LedgerEntry.objects.filter(mail__in=(g1, g3)).count() == 2
    assert not LedgerEntry.objects.filter(mail=bad_m).exists()
    assert _is_checked(partial_html, f"pick_{bad_m.pk}")
    assert _input_value(partial_html, f"amount_{bad_m.pk}") == "15.5"
    assert _selected_value(partial_html, f"target_{bad_m.pk}") == f"c:{food.pk}"
    assert _is_checked(partial_html, f"remember_{bad_m.pk}")
    assert escape(LEDGER_AMOUNT_MESSAGE) in partial_html


def test_stale_double_submit_missing_and_doubled_fields_refused(owner: Client) -> None:
    make_wallet("MB", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    _take(
        [
            RawMail("st1", _at(DEC_25, 1, 0), mb_card_mail(payee="STALE A")),
            RawMail("st2", _at(DEC_25, 1, 5), mb_card_mail(payee="STALE B")),
            RawMail("st3", _at(DEC_25, 1, 10), mb_card_mail(payee="STALE C")),
        ]
    )
    m1, m2, m3 = (BankMail.objects.get(message_id=mid) for mid in ("st1", "st2", "st3"))
    page = owner.get(ADMIN_REVIEW).content.decode()
    h = _hidden_fields(_form_by_action(page, ADMIN_REVIEW_MAILS))

    # Same page sent twice: first succeeds, second refused with MailChangedMeanwhile.
    first_payload = {
        f"pick_{m1.pk}": "1",
        f"state_{m1.pk}": h[f"state_{m1.pk}"],
        f"amount_{m1.pk}": "45000",
        f"target_{m1.pk}": f"c:{food.pk}",
    }
    r1 = owner.post(ADMIN_REVIEW_MAILS, first_payload, follow=True)
    assert "Đã ghi 1 khoản." in r1.content.decode()
    r2 = owner.post(ADMIN_REVIEW_MAILS, first_payload, follow=True)
    assert services.MailChangedMeanwhile.public_message in r2.content.decode()
    assert LedgerEntry.objects.filter(mail=m1).count() == 1

    # Row settled elsewhere meanwhile (skipped in another tab) -> refused.
    services.skip_mail(m2.pk, mode=PUBLIC)
    r3 = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m2.pk}": "1",
            f"state_{m2.pk}": h[f"state_{m2.pk}"],
            f"amount_{m2.pk}": "45000",
            f"target_{m2.pk}": f"c:{food.pk}",
        },
        follow=True,
    )
    assert services.MailChangedMeanwhile.public_message in r3.content.decode()

    # Missing amount field -> refused as changed meanwhile.
    missing_amt = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m3.pk}": "1",
            f"state_{m3.pk}": h[f"state_{m3.pk}"],
            f"target_{m3.pk}": f"c:{food.pk}",
        },
    )
    assert services.MailChangedMeanwhile.public_message in missing_amt.content.decode()
    assert not LedgerEntry.objects.filter(mail=m3).exists()

    # Doubled target field -> refused as changed meanwhile.
    doubled = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m3.pk}": "1",
            f"state_{m3.pk}": h[f"state_{m3.pk}"],
            f"amount_{m3.pk}": "45000",
            f"target_{m3.pk}": [f"c:{food.pk}", f"c:{food.pk}"],
        },
    )
    assert services.MailChangedMeanwhile.public_message in doubled.content.decode()
    assert not LedgerEntry.objects.filter(mail=m3).exists()


def test_101_waiting_mails_limit_and_combined_counts(owner: Client) -> None:
    bank = make_wallet("MB", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    services.create_recurring(
        mode=PUBLIC,
        now=vault.clock.now(),
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=food.pk,
        amount="4000000",
        unit=RepeatUnit.MONTH,
        every=1,
        first_on=DEC_25,
    )
    raws = [
        RawMail(
            f"m101x{i:03d}",
            _at(DEC_25, 0, 0) + timedelta(minutes=i),
            mb_card_mail(
                occurred=f"2026-12-25 {i // 60:02d}:{i % 60:02d}:00",
                payee=f"SHOP {i:03d}",
                card="400000....4321",
            ),
        )
        for i in range(101)
    ]
    _take(raws)

    # Home box & ledger button combine 1 repeat + 101 mails = 102!
    assert "102 khoản cần xem lại." in owner.get("/admin/").content.decode()
    assert "Cần xem lại (102)" in owner.get(ADMIN_LEDGER).content.decode()

    # Review page shows 100 oldest mails of 101, and also shows repeats section.
    page = owner.get(ADMIN_REVIEW).content.decode()
    assert "Khoản đến hạn" in page
    assert "Từ thư ngân hàng" in page
    assert "SHOP 000" in page
    assert "SHOP 099" in page
    assert "SHOP 100" not in page
    assert "Đang hiện 100 thư cũ nhất trong 101." in page


def test_two_cards_one_number_other_currency_and_closed_tail_checks(owner: Client) -> None:
    w_vnd = make_wallet("MB VND", opened_on=START, mail_tails="5555")
    w_usd = make_wallet(
        "MB USD", opened_on=START, currency_id=currency_id("USD"), mail_tails="5555"
    )
    w_closed = make_wallet("MB Đóng", opened_on=START, mail_tails="5555")
    services.update_wallet(
        w_closed.pk, mode=PUBLIC, now=vault.clock.now(), changes={"closed": True}
    )
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    _take(
        [
            RawMail(
                "sharedcur",
                _at(DEC_25, 1, 0),
                mb_card_mail(payee="SHARED CUR SHOP", amount="-45,000 VND", card="400000....5555"),
            ),
            RawMail(
                "unk4444",
                _at(DEC_25, 1, 5),
                mb_card_mail(payee="UNKNOWN 4444", amount="-45,000 VND", card="400000....4444"),
            ),
        ]
    )
    m_shared = BankMail.objects.get(message_id="sharedcur")
    page = owner.get(ADMIN_REVIEW).content.decode()
    # Closed wallet is NOT in the row's wallet dropdown.
    select_match = re.search(
        rf'<select\b[^>]*name="wallet_{m_shared.pk}"[^>]*>(.*?)</select>',
        page,
        re.DOTALL | re.IGNORECASE,
    )
    assert select_match is not None
    assert str(w_vnd.pk) in select_match.group(1)
    assert str(w_usd.pk) in select_match.group(1)
    assert str(w_closed.pk) not in select_match.group(1)

    # Choosing USD wallet for a VND mail -> MailOtherCurrency refusal, row stays.
    h = _hidden_fields(_form_by_action(page, ADMIN_REVIEW_MAILS))
    wrong_cur = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m_shared.pk}": "1",
            f"state_{m_shared.pk}": h[f"state_{m_shared.pk}"],
            f"wallet_{m_shared.pk}": str(w_usd.pk),
            f"target_{m_shared.pk}": f"c:{food.pk}",
        },
    )
    assert wrong_cur.status_code == 200
    assert (
        "Ví này dùng USD, còn thư ghi VND: bấm “Sửa rồi ghi” để nhập số tiền ví đã trừ."
        in wrong_cur.content.decode()
    )

    # Posting closed wallet to review/mails/tail/ -> WalletClosed refusal.
    closed_tail = owner.post(
        ADMIN_REVIEW_TAIL,
        {"tail": "4444", "tail_wallet_4444": str(w_closed.pk)},
        follow=True,
    )
    assert escape(WALLET_CLOSED_MESSAGE) in closed_tail.content.decode()
    w_closed.refresh_from_db()
    assert "4444" not in w_closed.mail_tails

    # Empty wallet for unknown tail 4444 -> specific prompt; bogus tail -> MailChangedMeanwhile.
    empty_tail = owner.post(
        ADMIN_REVIEW_TAIL,
        {"tail": "4444", "tail_wallet_4444": ""},
        follow=True,
    )
    assert "Chọn ví cho số cuối 4444 trước." in empty_tail.content.decode()

    bad_tail = owner.post(
        ADMIN_REVIEW_TAIL,
        {"tail": "123", "tail_wallet_123": str(w_vnd.pk)},
        follow=True,
    )
    assert services.MailChangedMeanwhile.public_message in bad_tail.content.decode()

    # Shared-tail row ticked with no wallet chosen -> "Chọn ví trước khi ghi."
    no_wallet_resp = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m_shared.pk}": "1",
            f"state_{m_shared.pk}": h[f"state_{m_shared.pk}"],
            f"wallet_{m_shared.pk}": "",
            f"target_{m_shared.pk}": f"c:{food.pk}",
        },
    )
    assert no_wallet_resp.status_code == 200
    assert "Chọn ví trước khi ghi." in no_wallet_resp.content.decode()


# --- "Sửa rồi ghi" for mail, check_failed, not_read, and ambiguous/stale add queries -------


def test_sua_roi_ghi_normal_check_failed_not_read_and_ambiguous_queries(owner: Client) -> None:
    bank = make_wallet("MB", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    repeat = services.create_recurring(
        mode=PUBLIC,
        now=vault.clock.now(),
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=food.pk,
        amount="4000000",
        unit=RepeatUnit.MONTH,
        every=1,
        first_on=DEC_25,
    )
    _take(
        [
            RawMail(
                "editnorm", _at(DEC_25, 1, 0), mb_card_mail(payee="EDIT SHOP", amount="-55,000 VND")
            ),
            RawMail(
                "editcf",
                _at(DEC_25, 1, 5),
                mb_card_mail(
                    payee="CF SHOP",
                    amount="-65,000 VND",
                    auth_results="mx.google.com; dmarc=fail header.from=mbbank.com.vn",
                ),
            ),
            RawMail(
                "editnr",
                _at(DEC_25, 1, 10),
                mb_card_mail(occurred="bad-date", payee="NR SHOP"),
            ),
        ]
    )
    m_norm = BankMail.objects.get(message_id="editnorm")
    m_cf = BankMail.objects.get(message_id="editcf")
    m_nr = BankMail.objects.get(message_id="editnr")
    st_norm = mail_reads.waiting_row_state(m_norm.pk, mode=PUBLIC)
    st_cf = mail_reads.waiting_row_state(m_cf.pk, mode=PUBLIC)
    st_nr = mail_reads.waiting_row_state(m_nr.pk, mode=PUBLIC)
    assert st_norm
    assert st_cf
    assert st_nr

    # Ambiguous or incomplete queries beside `state` are refused to review, never ordinary add!
    for bad_query in (
        "state=abc",
        f"mail={m_norm.pk}",
        f"mail={m_norm.pk}&state=wrong",
        f"mail={new_id()}&state=abc",
        f"mail={m_norm.pk}&repeat={repeat.pk}&due={DEC_25.isoformat()}&state={st_norm}",
    ):
        resp = owner.get(f"{ADMIN_LEDGER}add/?{bad_query}")
        assert resp.status_code == 302, bad_query
        assert resp["Location"] == ADMIN_REVIEW, bad_query

    # Normal mail "Sửa rồi ghi": prefilled + remember checkbox present -> saves via enter_mail.
    add_norm = owner.get(f"{ADMIN_LEDGER}add/?mail={m_norm.pk}&state={st_norm}")
    assert add_norm.status_code == 200
    norm_html = add_norm.content.decode()
    assert _input_value(norm_html, "amount") == "55000"
    assert _input_value(norm_html, "note") == "EDIT SHOP"
    assert _is_checked(norm_html, "remember")
    h_norm = _hidden_fields(norm_html)
    saved_norm = owner.post(
        f"{ADMIN_LEDGER}add/?mail={m_norm.pk}&state={st_norm}",
        {
            **h_norm,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(bank.pk),
            "amount": "55000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "EDIT SHOP sửa",
            "remember": "on",
        },
        follow=True,
    )
    assert saved_norm.redirect_chain[-1][0] == ADMIN_REVIEW
    e_norm = LedgerEntry.objects.get(mail=m_norm)
    assert (e_norm.note, e_norm.remember, e_norm.source) == (
        "EDIT SHOP sửa",
        True,
        LedgerSource.MAIL,
    )

    # Re-POSTing the settled mail form is refused as stale.
    stale_post = owner.post(
        f"{ADMIN_LEDGER}add/?mail={m_norm.pk}&state={st_norm}",
        {
            **h_norm,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(bank.pk),
            "amount": "55000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "twice",
        },
        follow=True,
    )
    assert stale_post.redirect_chain[-1][0] == ADMIN_REVIEW
    assert services.MailChangedMeanwhile.public_message in stale_post.content.decode()

    # check_failed "Sửa rồi ghi": "Lần sau tự ghi" is hidden!
    add_cf = owner.get(f"{ADMIN_LEDGER}add/?mail={m_cf.pk}&state={st_cf}")
    assert add_cf.status_code == 200
    cf_html = add_cf.content.decode()
    assert 'name="remember"' not in cf_html
    h_cf = _hidden_fields(cf_html)
    owner.post(
        f"{ADMIN_LEDGER}add/?mail={m_cf.pk}&state={st_cf}",
        {
            **h_cf,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(bank.pk),
            "amount": "65000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "CF đã kiểm tra",
        },
        follow=True,
    )
    assert LedgerEntry.objects.get(mail=m_cf).remember is False

    # not_read "Sửa rồi ghi": starts with sent day, empty amount & note, remember hidden, saves!
    add_nr = owner.get(f"{ADMIN_LEDGER}add/?mail={m_nr.pk}&state={st_nr}")
    assert add_nr.status_code == 200
    nr_html = add_nr.content.decode()
    assert 'name="remember"' not in nr_html
    assert _input_value(nr_html, "occurred_on") == DEC_25.isoformat()
    assert _input_value(nr_html, "amount") == ""
    assert _input_value(nr_html, "note") == ""
    h_nr = _hidden_fields(nr_html)
    saved_nr = owner.post(
        f"{ADMIN_LEDGER}add/?mail={m_nr.pk}&state={st_nr}",
        {
            **h_nr,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(bank.pk),
            "amount": "90000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "Tự nhập từ thư lỗi",
        },
        follow=True,
    )
    assert saved_nr.redirect_chain[-1][0] == ADMIN_REVIEW
    e_nr = LedgerEntry.objects.get(mail=m_nr)
    assert (e_nr.amount, e_nr.remember, e_nr.source) == (90_000, False, LedgerSource.MAIL)


# --- Wallet mail_tails form, waiting counts on wallet list & Đối chiếu, ledger change/filter ---


def test_wallet_mail_tails_waiting_counts_and_ledger_change_remember(owner: Client) -> None:
    bank = make_wallet("MB Bank", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    # Wallet form shows mail_tails with its spec help text and validates bad tails.
    change_url = f"{ADMIN_WALLETS}{bank.pk}/change/"
    w_page = owner.get(change_url)
    assert w_page.status_code == 200
    w_html = w_page.content.decode()
    assert "Ví dụ: 6789, 4321. Ví MoMo ghi momo." in w_html
    assert _input_value(w_html, "mail_tails") == "4321"

    bad_resp = owner.post(
        change_url,
        {
            **_hidden_fields(w_html),
            "wallet_type": bank.wallet_type,
            "opening_balance_text": "1500000",
            "opened_on": START.isoformat(),
            "mail_tails": "123",
            "note": bank.note,
        },
    )
    assert bad_resp.status_code == 200
    assert MAIL_TAILS_MESSAGE in bad_resp.content.decode()

    # 3 waiting mails on bank -> wallet list & Đối chiếu show waiting count with a link.
    _take(
        [RawMail(f"wcnt{i}", _at(DEC_25, 1, i), mb_card_mail(payee=f"WSHOP {i}")) for i in range(3)]
    )
    w_list = owner.get(ADMIN_WALLETS).content.decode()
    assert _link_with_text(w_list, "3 thư của ví này đang chờ xem lại.") == ADMIN_REVIEW

    w_checks = owner.get(f"{ADMIN_WALLETS}{bank.pk}/checks/").content.decode()
    assert _link_with_text(w_checks, "3 thư của ví này đang chờ xem lại.") == ADMIN_REVIEW

    # Ledger change page toggles `remember` via service and source filter filters mail entries.
    m0 = BankMail.objects.get(message_id="wcnt0")
    entry = services.enter_mail(
        m0.pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        values={"flow": LedgerFlow.EXPENSE, "category": food.pk},
        remember=True,
    )
    ch_url = f"{ADMIN_LEDGER}{entry.pk}/change/"
    ch_page = owner.get(ch_url)
    ch_html = ch_page.content.decode()
    assert "thư MB ngày 25/12/2026" in ch_html
    assert _is_checked(ch_html, "remember")
    updated = owner.post(
        ch_url,
        {
            **_hidden_fields(ch_html),
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(bank.pk),
            "amount": "45000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": entry.note,
            # untick remember
        },
        follow=True,
    )
    assert updated.status_code == 200
    assert updated.redirect_chain
    entry.refresh_from_db()
    assert entry.remember is False

    # Source filter lists Thư ngân hàng and shows the mail entry.
    filtered = owner.get(f"{ADMIN_LEDGER}?source=mail").content.decode()
    assert "Thư ngân hàng" in filtered
    assert entry.note in filtered


# --- "Thư ngân hàng" page (empty, 90-day skipped, newest 50 other, XSS, permissions, URLs) --


def test_mail_page_empty_all_skipped_paginated_newest_50_other_and_xss(owner: Client) -> None:
    # Empty state.
    empty = owner.get(ADMIN_MAIL)
    assert empty.status_code == 200
    assert "Chưa có thư nào." in empty.content.decode()

    make_wallet("MB", opened_on=START, mail_tails="4321")
    # Skipped 5 months ago is still shown! Plus XSS in payee & subject + 55 other mails.
    raws = [
        RawMail(
            "skipnew",
            _at(DEC_25, 1, 0),
            mb_card_mail(payee="<script>alert(1)</script> PAYEE"),
        ),
        RawMail(
            "skipold",
            _at(DEC_25, 1, 0) - timedelta(days=150),
            mb_card_mail(occurred="2026-07-28 08:00:00", payee="OLD SKIPPED 150D"),
        ),
        *(
            RawMail(
                f"oth{i:03d}",
                _at(DEC_25, 0, 0) + timedelta(minutes=i),
                advertising_mail(
                    subject=f"Quảng cáo {i:03d}" + (" <script>x()</script>" if i == 54 else "")
                ),
            )
            for i in range(55)
        ),
    ]
    _take(raws)
    m_new = BankMail.objects.get(message_id="skipnew")
    m_old = BankMail.objects.get(message_id="skipold")
    services.skip_mail(m_new.pk, mode=PUBLIC)
    services.skip_mail(m_old.pk, mode=PUBLIC)

    # Check XSS on review page too with a waiting XSS payee.
    _take([RawMail("waitxss", _at(DEC_25, 2, 0), mb_card_mail(payee="<b><script>bad()</script>"))])
    review_html = owner.get(ADMIN_REVIEW).content.decode()
    assert "<script>bad()</script>" not in review_html
    assert "&lt;script&gt;bad()&lt;/script&gt;" in review_html

    mail_html = owner.get(ADMIN_MAIL).content.decode()
    assert "Chưa có thư nào." not in mail_html
    assert "<script>alert(1)</script>" not in mail_html
    assert "&lt;script&gt;alert(1)&lt;/script&gt; PAYEE" in mail_html
    assert "OLD SKIPPED 150D" in mail_html
    assert "Thư khác" in mail_html
    assert "<script>x()</script>" not in mail_html
    assert "&lt;script&gt;x()&lt;/script&gt;" in mail_html
    # Newest 50 shown (005..054), oldest 5 omitted (000..004).
    assert "Quảng cáo 054" in mail_html
    assert "Quảng cáo 005" in mail_html
    assert "Quảng cáo 004" not in mail_html


def test_permissions_get_writes_nothing_and_no_title_in_urls(owner: Client) -> None:
    bank = make_wallet("MB", opened_on=START, mail_tails="4321")
    _take(
        [
            RawMail("permwait", _at(DEC_25, 1, 0), mb_card_mail(payee="SECRET PAYEE TITLE")),
            RawMail("permskip", _at(DEC_25, 1, 5), mb_card_mail(payee="SKIPPED PAYEE")),
            RawMail(
                "permunk",
                _at(DEC_25, 1, 10),
                mb_card_mail(payee="UNK PAYEE", card="400000....8888"),
            ),
        ]
    )
    m_wait = BankMail.objects.get(message_id="permwait")
    m_skip = BankMail.objects.get(message_id="permskip")
    services.skip_mail(m_skip.pk, mode=PUBLIC)

    # GET writes nothing and puts no payee/subject into any href or <title>.
    before_changes = SyncChange.objects.count()
    for url in (ADMIN_REVIEW, ADMIN_MAIL):
        resp = owner.get(url)
        assert resp.status_code == 200
        body = resp.content.decode()
        title_match = re.search(r"<title>(.*?)</title>", body, re.DOTALL | re.IGNORECASE)
        assert title_match is not None
        assert "SECRET PAYEE TITLE" not in title_match.group(1)
        for href in re.findall(r'href="([^"]+)"', body, re.IGNORECASE):
            assert "SECRET" not in href
            assert quote("SECRET") not in href
    assert SyncChange.objects.count() == before_changes

    # GET on POST-only endpoints redirects to the owning page and writes nothing; PUT/DELETE -> 405.
    for get_url, target_url in (
        (ADMIN_REVIEW_MAILS, ADMIN_REVIEW),
        (f"{ADMIN_REVIEW_MAILS}{m_wait.pk}/skip/", ADMIN_REVIEW),
        (ADMIN_REVIEW_TAIL, ADMIN_REVIEW),
        (f"{ADMIN_MAIL}{m_skip.pk}/reopen/", ADMIN_MAIL),
    ):
        get_resp = owner.get(get_url)
        assert get_resp.status_code == 302, get_url
        assert get_resp["Location"] == target_url, get_url
        assert owner.put(get_url).status_code == 405, get_url
    assert SyncChange.objects.count() == before_changes
    assert owner.post(ADMIN_MAIL, {}).status_code == 405

    # View-only staff user can GET both pages (read-only, no forms) and gets 403 on every POST.
    user = get_user_model().objects.get()
    user.is_superuser = False
    user.save(update_fields=["is_superuser"])
    assert owner.get(ADMIN_REVIEW).status_code == 403
    assert owner.get(ADMIN_MAIL).status_code == 403

    view_perm = Permission.objects.get(
        content_type__app_label="finance", codename="view_ledgerentry"
    )
    user.user_permissions.add(view_perm)

    v_review = owner.get(ADMIN_REVIEW)
    assert v_review.status_code == 200
    assert "Ghi các dòng đã chọn" not in v_review.content.decode()
    assert "Bỏ qua" not in v_review.content.decode()
    v_mail = owner.get(ADMIN_MAIL)
    assert v_mail.status_code == 200
    assert "Đưa lại" not in v_mail.content.decode()

    assert owner.post(ADMIN_REVIEW_MAILS, {}).status_code == 403
    assert owner.post(f"{ADMIN_REVIEW_MAILS}{m_wait.pk}/skip/", {}).status_code == 403
    assert (
        owner.post(ADMIN_REVIEW_TAIL, {"tail": "8888", "wallet": str(bank.pk)}).status_code == 403
    )
    assert owner.post(f"{ADMIN_MAIL}{m_skip.pk}/reopen/", {}).status_code == 403


# --- API: GET /api/bank-mail & POST /api/bank-mail/{id}, both modes ------------------------


def test_bank_mail_api_shape_actions_errors_and_both_modes(owner: Client) -> None:
    bank = make_wallet("MB", opened_on=START, mail_tails="4321")
    usd = make_wallet("USD", opened_on=START, currency_id=currency_id("USD"))
    momo = make_wallet("MoMo", opened_on=START, mail_tails="momo")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    _take(
        [
            RawMail(
                "api1", _at(DEC_25, 1, 0), mb_card_mail(payee="API SHOP 1", amount="-45,000 VND")
            ),
            RawMail(
                "api2", _at(DEC_25, 1, 5), mb_card_mail(payee="API SHOP 2", amount="-50,000 VND")
            ),
            RawMail(
                "api3", _at(DEC_25, 1, 10), mb_card_mail(payee="API UNK", card="400000....9999")
            ),
            RawMail("api4", _at(DEC_25, 1, 15), advertising_mail(subject="API Promo")),
        ]
    )
    m1, m2, m3 = (BankMail.objects.get(message_id=mid) for mid in ("api1", "api2", "api3"))
    services.skip_mail(m2.pk, mode=PUBLIC)

    # GET /api/bank-mail answers identically in PUBLIC and PRIVATE modes.
    pub = owner.get(API_BANK_MAIL)
    assert pub.status_code == 200
    pub_json = pub.json()
    unlock(owner)
    priv = owner.get(API_BANK_MAIL)
    assert priv.status_code == 200
    assert priv.json() == pub_json

    assert set(pub_json) == {
        "connection",
        "waiting",
        "waiting_total",
        "unknown_tails",
        "skipped",
        "skipped_total",
        "other",
    }
    assert pub_json["waiting_total"] == 2
    assert len(pub_json["waiting"]) == 2
    assert pub_json["unknown_tails"] == [{"tail": "9999", "kind": "mb_card"}]
    assert pub_json["skipped_total"] == 1
    assert len(pub_json["skipped"]) == 1
    assert pub_json["skipped"][0]["id"] == str(m2.pk)
    assert len(pub_json["other"]) == 1
    assert pub_json["other"][0]["subject"] == "API Promo"

    w_row1 = next(r for r in pub_json["waiting"] if r["id"] == str(m1.pk))
    w_row3 = next(r for r in pub_json["waiting"] if r["id"] == str(m3.pk))
    assert w_row1["wallet"] == str(bank.pk)
    assert w_row1["amount"] == "45000"
    assert w_row1["remember"] is True

    # Unknown id -> 404.
    r404 = owner.post(
        f"{API_BANK_MAIL}/{new_id()}",
        json.dumps({"action": "skip", "state": "x"}),
        content_type=JSON,
    )
    assert r404.status_code == 404

    # Missing flow for action='record' -> 422.
    r_no_flow = owner.post(
        f"{API_BANK_MAIL}/{m1.pk}",
        json.dumps({"action": "record", "state": w_row1["state"], "category": str(food.pk)}),
        content_type=JSON,
    )
    assert r_no_flow.status_code == 422

    # Wrong currency without amount -> 400 with service text.
    r_cur = owner.post(
        f"{API_BANK_MAIL}/{m3.pk}",
        json.dumps(
            {
                "action": "record",
                "state": w_row3["state"],
                "flow": "expense",
                "wallet": str(usd.pk),
                "category": str(food.pk),
            }
        ),
        content_type=JSON,
    )
    assert r_cur.status_code == 400
    assert r_cur.json() == {
        "detail": "Ví này dùng USD, còn thư ghi VND: bấm “Sửa rồi ghi” để nhập số tiền ví đã trừ."
    }

    # Record m1 as expense with custom note & remember=True.
    r_rec = owner.post(
        f"{API_BANK_MAIL}/{m1.pk}",
        json.dumps(
            {
                "action": "record",
                "state": w_row1["state"],
                "flow": "expense",
                "category": str(food.pk),
                "note": "API note",
                "occurred_on": DEC_25.isoformat(),
                "remember": True,
            }
        ),
        content_type=JSON,
    )
    assert r_rec.status_code == 200
    rec_data = r_rec.json()
    assert rec_data["mail_state"] == MailState.SETTLED
    assert rec_data["entry"]["note"] == "API note"
    assert rec_data["entry"]["source"] == LedgerSource.MAIL

    # Stale state -> 400 with MailChangedMeanwhile.
    r_stale = owner.post(
        f"{API_BANK_MAIL}/{m1.pk}",
        json.dumps({"action": "skip", "state": w_row1["state"]}),
        content_type=JSON,
    )
    assert r_stale.status_code == 400
    assert r_stale.json() == {"detail": services.MailChangedMeanwhile.public_message}

    # Skip m3 -> 200 settled.
    r_skip = owner.post(
        f"{API_BANK_MAIL}/{m3.pk}",
        json.dumps({"action": "skip", "state": w_row3["state"]}),
        content_type=JSON,
    )
    assert r_skip.status_code == 200
    assert r_skip.json()["mail_state"] == MailState.SETTLED
    assert r_skip.json()["entry"] is None

    # Reopen m2 -> 200 waiting -> record as transfer to MoMo!
    skip_state2 = pub_json["skipped"][0]["state"]
    r_reopen = owner.post(
        f"{API_BANK_MAIL}/{m2.pk}",
        json.dumps({"action": "reopen", "state": skip_state2}),
        content_type=JSON,
    )
    assert r_reopen.status_code == 200
    assert r_reopen.json()["mail_state"] == MailState.WAITING
    new_wait_state = r_reopen.json()["state"]

    r_tr = owner.post(
        f"{API_BANK_MAIL}/{m2.pk}",
        json.dumps(
            {
                "action": "record",
                "state": new_wait_state,
                "flow": "transfer",
                "to_wallet": str(momo.pk),
                "amount": "50000",
                "remember": False,
            }
        ),
        content_type=JSON,
    )
    assert r_tr.status_code == 200
    assert r_tr.json()["entry"]["flow"] == LedgerFlow.TRANSFER
    assert r_tr.json()["entry"]["to_wallet"] == str(momo.pk)


# --- Review round 1 tests (Findings 1, 2, 3, 4) -------------------------------------------


def test_finding_1_foreign_amount_unchanged_refused_in_form_service_and_api(
    owner: Client,
) -> None:
    w_vnd = make_wallet("MB VND", opened_on=START, mail_tails="4321, 5555")
    w_usd = make_wallet(
        "MB USD", opened_on=START, currency_id=currency_id("USD"), mail_tails="5555"
    )
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    _take(
        [
            # Case 1: -12.00 USD, unknown tail 9999 -> VND wallet, amount unchanged ("12").
            RawMail(
                "f1usdunk",
                _at(DEC_25, 1, 0),
                mb_card_mail(amount="-12.00 USD", payee="USD UNK", card="400000....9999"),
            ),
            # Case 2: -45,000 VND, shared tail 5555 -> USD wallet, amount unchanged ("45000").
            RawMail(
                "f1vndshr",
                _at(DEC_25, 1, 5),
                mb_card_mail(amount="-45,000 VND", payee="VND SHARED", card="400000....5555"),
            ),
            # Case 3: -45,000 VND on known VND tail 4321 -> owner switches wallet to USD on form.
            RawMail(
                "f1vndknown",
                _at(DEC_25, 1, 10),
                mb_card_mail(amount="-45,000 VND", payee="VND KNOWN", card="400000....4321"),
            ),
        ]
    )
    m_usd_unk = BankMail.objects.get(message_id="f1usdunk")
    m_vnd_shr = BankMail.objects.get(message_id="f1vndshr")
    m_vnd_known = BankMail.objects.get(message_id="f1vndknown")

    cases = [
        (
            m_usd_unk,
            w_vnd,
            "12",
            "305000",
            305_000,
            "Thư ghi 12.00 USD.",
            "Thư ghi 12.00 USD, còn ví này dùng VND: nhập số tiền ví đã trừ.",
            "Thư ghi 12.00 USD, còn ví này dùng VND: nhập số tiền ví đã trừ.",
        ),
        (
            m_vnd_shr,
            w_usd,
            "45000",
            "1.80",
            180,
            "Thư ghi 45 000 VND.",
            "Thư ghi 45 000 VND, còn ví này dùng USD: nhập số tiền ví đã trừ.",
            "Thư ghi 45 000 VND, còn ví này dùng USD: nhập số tiền ví đã trừ.",
        ),
        (
            m_vnd_known,
            w_usd,
            "45000",
            "1.85",
            185,
            "Thư ghi 45 000 VND.",
            "Thư ghi 45 000 VND, còn ví này dùng USD: nhập số tiền ví đã trừ.",
            "App điền 45 000 VND, còn ví này dùng USD: nhập số tiền của ví này.",
        ),
    ]
    for (
        mail,
        chosen_wallet,
        raw_same,
        right_amount,
        expected_minor,
        help_prefix,
        err_text,
        form_err_text,
    ) in cases:
        tok = mail_reads.waiting_row_state(mail.pk, mode=PUBLIC)
        assert tok is not None

        # Direct service call refuses with the exact message.
        with pytest.raises(services.MailForeignAmountUnchanged) as exc_info:
            services.enter_mail(
                mail.pk,
                mode=PUBLIC,
                now=vault.clock.now(),
                values={
                    "flow": LedgerFlow.EXPENSE,
                    "wallet": chosen_wallet.pk,
                    "category": food.pk,
                    "amount": raw_same,
                },
                expected_state=tok,
            )
        assert exc_info.value.public_message == err_text

        # API refuses with 400 and the exact message.
        api_bad = owner.post(
            f"{API_BANK_MAIL}/{mail.pk}",
            json.dumps(
                {
                    "action": "record",
                    "state": tok,
                    "flow": "expense",
                    "wallet": str(chosen_wallet.pk),
                    "category": str(food.pk),
                    "amount": raw_same,
                }
            ),
            content_type=JSON,
        )
        assert api_bad.status_code == 400
        assert api_bad.json() == {"detail": err_text}

        # Admin "Sửa rồi ghi" shows "Thư ghi ..." help text and refuses unchanged amount.
        add_url = f"{ADMIN_LEDGER}add/?mail={mail.pk}&state={tok}"
        add_page = owner.get(add_url)
        assert add_page.status_code == 200
        add_html = add_page.content.decode()
        assert help_prefix in add_html
        hidden = _hidden_fields(add_html)

        bad_post = owner.post(
            add_url,
            {
                **hidden,
                "flow": LedgerFlow.EXPENSE,
                "wallet": str(chosen_wallet.pk),
                "amount": raw_same,
                "category": str(food.pk),
                "to_wallet": "",
                "to_amount": "",
                "occurred_on": DEC_25.isoformat(),
                "note": "giữ nguyên",
            },
        )
        assert bad_post.status_code == 200
        bad_html = bad_post.content.decode()
        assert form_err_text in bad_html
        assert _input_value(bad_html, "note") == "giữ nguyên"
        assert not LedgerEntry.objects.filter(mail=mail).exists()

        # Submitting with the right converted amount stores it cleanly.
        good_post = owner.post(
            add_url,
            {
                **_hidden_fields(bad_html),
                "flow": LedgerFlow.EXPENSE,
                "wallet": str(chosen_wallet.pk),
                "amount": right_amount,
                "category": str(food.pk),
                "to_wallet": "",
                "to_amount": "",
                "occurred_on": DEC_25.isoformat(),
                "note": "đã đổi số",
            },
            follow=True,
        )
        assert good_post.redirect_chain[-1][0] == ADMIN_REVIEW
        saved = LedgerEntry.objects.get(mail=mail)
        assert (saved.wallet_id, saved.amount) == (chosen_wallet.pk, expected_minor)


def test_finding_2_single_form_keeps_typed_values_enter_button_two_tails_and_100_rows(
    owner: Client,
) -> None:
    bank = make_wallet("MB chính", opened_on=START, mail_tails="4321")
    bank2 = make_wallet("MB phụ", opened_on=START)
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    coffee = make_category("Cà phê", flow=CategoryFlow.EXPENSE, parent_id=food.pk)

    # Teach an estimate of 315000 for 12.34 USD at ABROAD SHOP.
    _take(
        [
            RawMail(
                "f2seed",
                _at(DEC_25, 0, 10),
                mb_card_mail(amount="-12.34 USD", payee="ABROAD SHOP", card="400000....4321"),
            )
        ]
    )
    services.enter_mail(
        BankMail.objects.get(message_id="f2seed").pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        values={"flow": LedgerFlow.EXPENSE, "category": food.pk, "amount": "315000"},
        remember=True,
    )

    # (a) Estimate 315000, owner types 314600, tick off -> submit -> stays 200 with 314600!
    _take(
        [
            RawMail(
                "f2a",
                _at(DEC_25, 1, 0),
                mb_card_mail(amount="-12.34 USD", payee="ABROAD SHOP", card="400000....4321"),
            ),
            RawMail("f2b1", _at(DEC_25, 1, 5), mb_card_mail(payee="SHOP B1", amount="-20,000 VND")),
            RawMail(
                "f2b2", _at(DEC_25, 1, 10), mb_card_mail(payee="SHOP B2", amount="-30,000 VND")
            ),
            RawMail(
                "f2skip", _at(DEC_25, 1, 15), mb_card_mail(payee="SKIP ME", amount="-40,000 VND")
            ),
            RawMail(
                "f2u1",
                _at(DEC_25, 1, 20),
                mb_card_mail(payee="UNK 1111", card="400000....1111"),
            ),
            RawMail(
                "f2u2",
                _at(DEC_25, 1, 25),
                mb_card_mail(payee="UNK 2222", card="400000....2222"),
            ),
        ]
    )
    m_a, m_b1, m_b2, m_skip, m_u1, m_u2 = (
        BankMail.objects.get(message_id=mid)
        for mid in ("f2a", "f2b1", "f2b2", "f2skip", "f2u1", "f2u2")
    )

    page = owner.get(ADMIN_REVIEW).content.decode()
    mail_form = _form_by_action(page, ADMIN_REVIEW_MAILS)
    # First submit button of the mail form is "Ghi các dòng đã chọn" (default form action).
    first_submit = re.search(r"<button\b[^>]*type=\"submit\"[^>]*>", mail_form, re.IGNORECASE)
    assert first_submit is not None
    assert "formaction=" not in first_submit.group(0).lower()
    # No separate skip or tail <form> tags exist (only the single mail form beside admin logout).
    content_forms = [f for f in _forms(page) if 'id="logout-form"' not in f]
    assert len(content_forms) == 1

    h = _hidden_fields(mail_form)
    base_post = {
        f"state_{m_a.pk}": h[f"state_{m_a.pk}"],
        f"amount_{m_a.pk}": "314600",
        f"target_{m_a.pk}": f"c:{food.pk}",
        f"remember_{m_a.pk}": "1",
        f"state_{m_b1.pk}": h[f"state_{m_b1.pk}"],
        f"amount_{m_b1.pk}": "20000",
        f"target_{m_b1.pk}": f"c:{coffee.pk}",
        f"remember_{m_b1.pk}": "1",
        f"state_{m_b2.pk}": h[f"state_{m_b2.pk}"],
        f"amount_{m_b2.pk}": "30000",
        f"target_{m_b2.pk}": f"c:{food.pk}",
        f"state_{m_skip.pk}": h[f"state_{m_skip.pk}"],
        f"amount_{m_skip.pk}": "40000",
        f"target_{m_skip.pk}": "",
        f"state_{m_u1.pk}": h[f"state_{m_u1.pk}"],
        f"state_{m_u2.pk}": h[f"state_{m_u2.pk}"],
        "tail_wallet_1111": str(bank2.pk),
        "tail_wallet_2222": str(bank.pk),
    }

    # (a) Submit with nothing ticked -> 200, warning, 314600 is kept!
    r_none = owner.post(ADMIN_REVIEW_MAILS, base_post)
    assert r_none.status_code == 200
    html_a = r_none.content.decode()
    assert "Chọn “Ghi” ở các dòng muốn ghi trước." in html_a
    assert _input_value(html_a, f"amount_{m_a.pk}") == "314600"
    assert _selected_value(html_a, f"target_{m_b1.pk}") == f"c:{coffee.pk}"

    # (b) Press "Bỏ qua" on m_skip while other rows are filled -> 200, m_skip gone, others kept!
    r_skip = owner.post(f"{ADMIN_REVIEW_MAILS}{m_skip.pk}/skip/", base_post)
    assert r_skip.status_code == 200
    html_b = r_skip.content.decode()
    assert "Đã bỏ qua thư này." in html_b
    assert "SKIP ME" not in html_b
    assert _input_value(html_b, f"amount_{m_a.pk}") == "314600"
    assert _selected_value(html_b, f"target_{m_b1.pk}") == f"c:{coffee.pk}"
    assert _selected_value(html_b, f"target_{m_b2.pk}") == f"c:{food.pk}"

    # "Lưu" for tail 1111 (two unknown numbers on page) saves ONLY 1111 and keeps other rows!
    r_tail = owner.post(ADMIN_REVIEW_TAIL, {**base_post, "tail": "1111"})
    assert r_tail.status_code == 200
    html_t = r_tail.content.decode()
    assert "Đã lưu số cuối 1111." in html_t
    bank2.refresh_from_db()
    bank.refresh_from_db()
    assert bank2.mail_tails == "1111"
    assert "2222" not in bank.mail_tails
    assert "Số cuối 2222 (thẻ MB) là ví nào?" in html_t
    assert _input_value(html_t, f"amount_{m_a.pk}") == "314600"
    assert _selected_value(html_t, f"target_{m_b1.pk}") == f"c:{coffee.pk}"

    # Enter 1 of 3 filled-in rows (m_a ticked) -> m_b1 & m_b2 keep values and stay unticked.
    r_one = owner.post(ADMIN_REVIEW_MAILS, {**base_post, f"pick_{m_a.pk}": "1"})
    assert r_one.status_code == 200
    html_one = r_one.content.decode()
    assert "Đã ghi 1 khoản." in html_one
    assert LedgerEntry.objects.get(mail=m_a).amount == 314_600
    assert _selected_value(html_one, f"target_{m_b1.pk}") == f"c:{coffee.pk}"
    assert not _is_checked(html_one, f"pick_{m_b1.pk}")
    assert _selected_value(html_one, f"target_{m_b2.pk}") == f"c:{food.pk}"
    assert not _is_checked(html_one, f"pick_{m_b2.pk}")
    assert not _is_checked(html_one, f"remember_{m_b2.pk}")

    # Full page of 100 rows posted together stays under Django's 1000-field limit!
    _take(
        [
            RawMail(
                f"f2full{i:03d}",
                _at(DEC_25, 2, 0) + timedelta(seconds=i),
                mb_card_mail(
                    occurred=f"2026-12-25 10:{i // 60:02d}:{i % 60:02d}",
                    payee=f"FULL {i:03d}",
                    card="400000....4321",
                ),
            )
            for i in range(100)
        ]
    )
    full_html = owner.get(ADMIN_REVIEW).content.decode()
    full_hidden = _hidden_fields(_form_by_action(full_html, ADMIN_REVIEW_MAILS))
    state_items = {k: v for k, v in full_hidden.items() if k.startswith("state_")}
    assert len(state_items) == 100
    full_post: dict[str, str] = {}
    for key, val in state_items.items():
        sid = key.removeprefix("state_")
        full_post[f"state_{sid}"] = val
        if f'name="pick_{sid}"' in full_html:
            full_post[f"pick_{sid}"] = "1"
            full_post[f"amount_{sid}"] = "45000"
            full_post[f"target_{sid}"] = f"c:{food.pk}"
            full_post[f"remember_{sid}"] = "1"
    assert len(full_post) < 1000
    full_resp = owner.post(ADMIN_REVIEW_MAILS, full_post, follow=True)
    assert full_resp.status_code == 200
    assert "Đã ghi" in full_resp.content.decode()


def test_finding_3_changed_meanwhile_comes_back_unticked_with_fresh_amount_and_wallet(
    owner: Client,
) -> None:
    w_vnd = make_wallet("MB VND", opened_on=START, mail_tails="4321, 6789")
    w_usd = make_wallet("MB USD", opened_on=START, currency_id=currency_id("USD"))
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    # Scenario A: 12 USD mail on VND wallet, 314600 typed -> tail moves to USD wallet meanwhile!
    _take(
        [
            RawMail(
                "f3a",
                _at(DEC_25, 1, 0),
                mb_card_mail(amount="-12.00 USD", payee="SHOP MOVE", card="400000....4321"),
            )
        ]
    )
    m_a = BankMail.objects.get(message_id="f3a")
    page_a = owner.get(ADMIN_REVIEW).content.decode()
    h_a = _hidden_fields(_form_by_action(page_a, ADMIN_REVIEW_MAILS))

    # Move tail 4321 from VND wallet to USD wallet while page is open.
    services.update_wallet(
        w_vnd.pk, mode=PUBLIC, now=vault.clock.now(), changes={"mail_tails": "6789"}
    )
    services.update_wallet(
        w_usd.pk, mode=PUBLIC, now=vault.clock.now(), changes={"mail_tails": "4321"}
    )

    resp_a = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m_a.pk}": "1",
            f"state_{m_a.pk}": h_a[f"state_{m_a.pk}"],
            f"amount_{m_a.pk}": "314600",
            f"target_{m_a.pk}": f"c:{food.pk}",
            f"remember_{m_a.pk}": "1",
        },
    )
    assert resp_a.status_code == 200
    html_a = resp_a.content.decode()
    assert services.MailChangedMeanwhile.public_message in html_a
    assert not _is_checked(html_a, f"pick_{m_a.pk}")
    assert _input_value(html_a, f"amount_{m_a.pk}") == "12.00"
    assert _selected_value(html_a, f"target_{m_a.pk}") == f"c:{food.pk}"
    assert not LedgerEntry.objects.filter(mail=m_a).exists()

    # Scenario B: MoMo paid from MB + MB transfer of same payment both ticked together!
    _take(
        [
            RawMail(
                "f3momo",
                _at(DEC_25, 2, 0),
                momo_mail(
                    occurred="2026-12-25 09:00:00",
                    amount="150.000",
                    payee="Shop Trùng",
                    reference="F3MOMO1",
                    paid_from="MB Bank",
                ),
            ),
            RawMail(
                "f3mb",
                _at(DEC_25, 2, 5),
                mb_transfer_mail(
                    occurred="25-12-2026 09:00:00",
                    amount="(VND) 150,000.00",
                    payee="MOMO - 0000999999",
                    reference="FTF3MB1",
                    account="MB - 0000996789 (VND)",
                ),
            ),
        ]
    )
    m_momo = BankMail.objects.get(message_id="f3momo")
    m_mb = BankMail.objects.get(message_id="f3mb")
    page_b = owner.get(ADMIN_REVIEW).content.decode()
    h_b = _hidden_fields(_form_by_action(page_b, ADMIN_REVIEW_MAILS))

    resp_b = owner.post(
        ADMIN_REVIEW_MAILS,
        {
            f"pick_{m_momo.pk}": "1",
            f"state_{m_momo.pk}": h_b[f"state_{m_momo.pk}"],
            f"wallet_{m_momo.pk}": str(w_vnd.pk),
            f"target_{m_momo.pk}": f"c:{food.pk}",
            f"pick_{m_mb.pk}": "1",
            f"state_{m_mb.pk}": h_b[f"state_{m_mb.pk}"],
            f"amount_{m_mb.pk}": "150000",
            f"target_{m_mb.pk}": f"c:{food.pk}",
        },
    )
    assert resp_b.status_code == 200
    html_b = resp_b.content.decode()
    assert LedgerEntry.objects.filter(mail=m_momo).exists()
    assert not LedgerEntry.objects.filter(mail=m_mb).exists()
    assert services.MailChangedMeanwhile.public_message in html_b
    assert not _is_checked(html_b, f"pick_{m_mb.pk}")
    assert _input_value(html_b, f"amount_{m_mb.pk}") == "150000"
    assert _selected_value(html_b, f"target_{m_mb.pk}") == f"c:{food.pk}"


def test_finding_4_skipped_mails_pagination_admin_and_api(owner: Client) -> None:
    make_wallet("MB", opened_on=START, mail_tails="4321")
    # 205 skipped mails spanning > 5 months -> 3 pages (100, 100, 5), newest first.
    raws = [
        RawMail(
            f"skp{i:03d}",
            _at(DEC_25, 0, 0) - timedelta(days=210 - i),
            mb_card_mail(
                occurred=(DEC_25 - timedelta(days=210 - i)).strftime("%Y-%m-%d 08:00:00"),
                payee=f"SKIPPED {i:03d}",
                card="400000....4321",
            ),
        )
        for i in range(205)
    ]
    _take(raws)
    for mail in BankMail.objects.all():
        services.skip_mail(mail.pk, mode=PUBLIC)

    # Admin page 1: Trang 1/3, Trang sau, newest 100 (204..105).
    p1 = owner.get(ADMIN_MAIL).content.decode()
    assert "Trang 1/3" in p1
    assert "Trang sau" in p1
    assert "Trang trước" not in p1
    assert "SKIPPED 204" in p1
    assert "SKIPPED 105" in p1
    assert "SKIPPED 104" not in p1

    # Admin page 2: ?p=2, Trang 2/3, Trang trước & Trang sau, 104..005.
    p2 = owner.get(f"{ADMIN_MAIL}?p=2").content.decode()
    assert "Trang 2/3" in p2
    assert "Trang trước" in p2
    assert "Trang sau" in p2
    assert "SKIPPED 104" in p2
    assert "SKIPPED 005" in p2

    # Wrong page numbers clamp to nearest page (99 -> page 3, bad/0 -> page 1).
    p_hi = owner.get(f"{ADMIN_MAIL}?p=99").content.decode()
    assert "Trang 3/3" in p_hi
    assert "SKIPPED 004" in p_hi
    assert "SKIPPED 000" in p_hi
    assert "Trang 1/3" in owner.get(f"{ADMIN_MAIL}?p=bad").content.decode()
    assert "Trang 1/3" in owner.get(f"{ADMIN_MAIL}?p=0").content.decode()

    # API skipped_page & skipped_total.
    api1 = owner.get(API_BANK_MAIL).json()
    assert api1["skipped_total"] == 205
    assert len(api1["skipped"]) == 100
    assert api1["skipped"][0]["payee"] == "SKIPPED 204"
    api3 = owner.get(f"{API_BANK_MAIL}?skipped_page=3").json()
    assert api3["skipped_total"] == 205
    assert len(api3["skipped"]) == 5
    assert api3["skipped"][-1]["payee"] == "SKIPPED 000"


# --- Review round 2 tests (Findings 1, 2, 3) ----------------------------------------------


def test_round_2_finding_1_prefilled_amount_wrong_currency_for_mail_and_repeat(
    owner: Client,
) -> None:
    w_vnd = make_wallet("MB VND 1", opened_on=START, mail_tails="4321")
    w_vnd2 = make_wallet("MB VND 2", opened_on=START)
    w_usd = make_wallet(
        "MB USD", opened_on=START, currency_id=currency_id("USD"), mail_tails="8888"
    )
    w_eur = make_wallet("MB EUR", opened_on=START, currency_id=currency_id("EUR"))
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    # Seed estimate of 315000 VND for -12.00 USD at EST SHOP on w_vnd.
    _take(
        [
            RawMail(
                "r2seed",
                _at(DEC_25, 0, 10),
                mb_card_mail(amount="-12.00 USD", payee="EST SHOP", card="400000....4321"),
            )
        ]
    )
    services.enter_mail(
        BankMail.objects.get(message_id="r2seed").pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        values={"flow": LedgerFlow.EXPENSE, "category": food.pk, "amount": "315000"},
        remember=True,
    )

    _take(
        [
            # Estimate 315000 VND on w_vnd -> changed to USD, then EUR, then stored as 12 USD.
            RawMail(
                "r2est",
                _at(DEC_25, 1, 0),
                mb_card_mail(amount="-12.00 USD", payee="EST SHOP", card="400000....4321"),
            ),
            # Known USD wallet ("12.00" filled in) -> changed to EUR -> refused.
            RawMail(
                "r2usdeur",
                _at(DEC_25, 1, 5),
                mb_card_mail(amount="-12.00 USD", payee="USD SHOP", card="400000....8888"),
            ),
            # Known VND wallet, no estimate -> typing raw "12" still refuses on amount (no 500).
            RawMail(
                "r2noest",
                _at(DEC_25, 1, 10),
                mb_card_mail(amount="-12.00 USD", payee="NO EST SHOP", card="400000....4321"),
            ),
            # Known VND wallet -> changed to ANOTHER VND wallet unchanged -> stored cleanly.
            RawMail(
                "r2samecur",
                _at(DEC_25, 1, 15),
                mb_card_mail(amount="-45,000 VND", payee="SAME CUR", card="400000....4321"),
            ),
        ]
    )
    m_est, m_usd_eur, m_no_est, m_same = (
        BankMail.objects.get(message_id=mid)
        for mid in ("r2est", "r2usdeur", "r2noest", "r2samecur")
    )

    # 1. Estimate 315000 VND -> USD & EUR unchanged refused; 12 on USD stored as 12.00 USD.
    tok_est = mail_reads.waiting_row_state(m_est.pk, mode=PUBLIC)
    assert tok_est is not None
    est_url = f"{ADMIN_LEDGER}add/?mail={m_est.pk}&state={tok_est}"
    est_html = owner.get(est_url).content.decode()
    assert _input_value(est_html, "amount") == "315000"
    est_hidden = _hidden_fields(est_html)

    bad_usd = owner.post(
        est_url,
        {
            **est_hidden,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "315000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "giữ note usd",
        },
    )
    assert bad_usd.status_code == 200
    assert (
        "App điền 315 000 VND, còn ví này dùng USD: nhập số tiền của ví này."
        in bad_usd.content.decode()
    )
    assert _input_value(bad_usd.content.decode(), "note") == "giữ note usd"
    assert not LedgerEntry.objects.filter(mail=m_est).exists()

    bad_eur = owner.post(
        est_url,
        {
            **est_hidden,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_eur.pk),
            "amount": "315000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "giữ note eur",
        },
    )
    assert bad_eur.status_code == 200
    assert (
        "App điền 315 000 VND, còn ví này dùng EUR: nhập số tiền của ví này."
        in bad_eur.content.decode()
    )
    assert not LedgerEntry.objects.filter(mail=m_est).exists()

    ok_usd = owner.post(
        est_url,
        {
            **est_hidden,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "12",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "đúng 12 USD",
        },
        follow=True,
    )
    assert ok_usd.redirect_chain[-1][0] == ADMIN_REVIEW
    saved_est = LedgerEntry.objects.get(mail=m_est)
    assert (saved_est.wallet_id, saved_est.amount) == (w_usd.pk, 1200)

    # 2. Known USD wallet ("12.00" filled in) -> changed to EUR wallet unchanged -> refused!
    tok_ue = mail_reads.waiting_row_state(m_usd_eur.pk, mode=PUBLIC)
    assert tok_ue is not None
    ue_url = f"{ADMIN_LEDGER}add/?mail={m_usd_eur.pk}&state={tok_ue}"
    ue_html = owner.get(ue_url).content.decode()
    assert _input_value(ue_html, "amount") == "12.00"
    bad_ue = owner.post(
        ue_url,
        {
            **_hidden_fields(ue_html),
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_eur.pk),
            "amount": "12.00",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "usd sang eur",
        },
    )
    assert bad_ue.status_code == 200
    assert (
        "App điền 12.00 USD, còn ví này dùng EUR: nhập số tiền của ví này."
        in bad_ue.content.decode()
    )
    assert not LedgerEntry.objects.filter(mail=m_usd_eur).exists()

    # 3. Known VND wallet with no estimate -> typing raw "12" still refuses on amount (no 500)!
    tok_ne = mail_reads.waiting_row_state(m_no_est.pk, mode=PUBLIC)
    assert tok_ne is not None
    ne_url = f"{ADMIN_LEDGER}add/?mail={m_no_est.pk}&state={tok_ne}"
    ne_html = owner.get(ne_url).content.decode()
    assert _input_value(ne_html, "amount") == ""
    bad_ne = owner.post(
        ne_url,
        {
            **_hidden_fields(ne_html),
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_vnd.pk),
            "amount": "12",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "raw usd",
        },
    )
    assert bad_ne.status_code == 200
    assert (
        "Thư ghi 12.00 USD, còn ví này dùng VND: nhập số tiền ví đã trừ." in bad_ne.content.decode()
    )
    assert not LedgerEntry.objects.filter(mail=m_no_est).exists()

    # 4. Known VND wallet -> another VND wallet unchanged -> stored cleanly!
    tok_same = mail_reads.waiting_row_state(m_same.pk, mode=PUBLIC)
    assert tok_same is not None
    same_url = f"{ADMIN_LEDGER}add/?mail={m_same.pk}&state={tok_same}"
    same_html = owner.get(same_url).content.decode()
    ok_same = owner.post(
        same_url,
        {
            **_hidden_fields(same_html),
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_vnd2.pk),
            "amount": "45000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "ví vnd khác",
        },
        follow=True,
    )
    assert ok_same.redirect_chain[-1][0] == ADMIN_REVIEW
    assert LedgerEntry.objects.get(mail=m_same).wallet_id == w_vnd2.pk

    # 5. Repeat 4 000 000 VND -> USD wallet unchanged refused; right figure stored.
    #    And a second repeat -> another VND wallet unchanged -> stored!
    rep1 = services.create_recurring(
        mode=PUBLIC,
        now=vault.clock.now(),
        name="Tiền nhà",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_vnd.pk,
        category_id=food.pk,
        amount="4000000",
        unit=RepeatUnit.MONTH,
        every=1,
        first_on=DEC_25,
    )
    rep2 = services.create_recurring(
        mode=PUBLIC,
        now=vault.clock.now(),
        name="Tiền mạng",
        flow=LedgerFlow.EXPENSE,
        wallet_id=w_vnd.pk,
        category_id=food.pk,
        amount="250000",
        unit=RepeatUnit.MONTH,
        every=1,
        first_on=DEC_25,
    )
    review_html = owner.get(ADMIN_REVIEW).content.decode()
    rep1_match = re.search(rf'href="([^"]*repeat={rep1.pk}[^"]*)"', review_html, re.IGNORECASE)
    rep2_match = re.search(rf'href="([^"]*repeat={rep2.pk}[^"]*)"', review_html, re.IGNORECASE)
    assert rep1_match is not None
    assert rep2_match is not None
    rep1_url = html_lib.unescape(rep1_match.group(1))
    rep2_url = html_lib.unescape(rep2_match.group(1))

    rep1_html = owner.get(rep1_url).content.decode()
    rep1_hidden = _hidden_fields(rep1_html)
    bad_rep = owner.post(
        rep1_url,
        {
            **rep1_hidden,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "4000000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "Tiền nhà giữ",
        },
    )
    assert bad_rep.status_code == 200
    assert (
        "App điền 4 000 000 VND, còn ví này dùng USD: nhập số tiền của ví này."
        in bad_rep.content.decode()
    )
    assert _input_value(bad_rep.content.decode(), "note") == "Tiền nhà giữ"
    assert not LedgerEntry.objects.filter(note="Tiền nhà giữ").exists()

    ok_rep = owner.post(
        rep1_url,
        {
            **rep1_hidden,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "155.00",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "Tiền nhà USD",
        },
        follow=True,
    )
    assert ok_rep.redirect_chain[-1][0] == ADMIN_REVIEW
    saved_rep = LedgerEntry.objects.get(note="Tiền nhà USD")
    assert (saved_rep.wallet_id, saved_rep.amount) == (w_usd.pk, 15_500)

    rep2_html = owner.get(rep2_url).content.decode()
    ok_rep2 = owner.post(
        rep2_url,
        {
            **_hidden_fields(rep2_html),
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_vnd2.pk),
            "amount": "250000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "Tiền mạng VND 2",
        },
        follow=True,
    )
    assert ok_rep2.redirect_chain[-1][0] == ADMIN_REVIEW
    assert LedgerEntry.objects.get(note="Tiền mạng VND 2").wallet_id == w_vnd2.pk


def test_round_2_finding_2_unticked_row_recomputes_defaults_but_keeps_typed(
    owner: Client,
) -> None:
    w_vnd = make_wallet("MB VND", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    coffee = make_category("Cà phê", flow=CategoryFlow.EXPENSE, parent_id=food.pk)

    # Seed last choice "Cà phê" (remember=False so later mails still wait!) for CAFE SHOP,
    # and estimate 315000 for 12.34 USD at USD SHOP.
    _take(
        [
            RawMail(
                "r2f2s1",
                _at(DEC_25, 0, 5),
                mb_card_mail(amount="-45,000 VND", payee="CAFE SHOP", card="400000....4321"),
            ),
            RawMail(
                "r2f2s2",
                _at(DEC_25, 0, 10),
                mb_card_mail(amount="-12.34 USD", payee="USD SHOP", card="400000....4321"),
            ),
        ]
    )
    services.enter_mail(
        BankMail.objects.get(message_id="r2f2s1").pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=False,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="r2f2s2").pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        values={"flow": LedgerFlow.EXPENSE, "category": food.pk, "amount": "315000"},
        remember=True,
    )

    _take(
        [
            # (A) Two CAFE SHOP mails: both start with "Cà phê".
            RawMail(
                "r2a1", _at(DEC_25, 1, 0), mb_card_mail(payee="CAFE SHOP", amount="-45,000 VND")
            ),
            RawMail(
                "r2a2", _at(DEC_25, 1, 5), mb_card_mail(payee="CAFE SHOP", amount="-45,000 VND")
            ),
            # (B) Two 12.34 USD mails: both start estimated at 315000.
            RawMail(
                "r2b1", _at(DEC_25, 1, 10), mb_card_mail(payee="USD SHOP", amount="-12.34 USD")
            ),
            RawMail(
                "r2b2", _at(DEC_25, 1, 15), mb_card_mail(payee="USD SHOP", amount="-12.34 USD")
            ),
            # (C) Card mail without "Ghi là" (remember starts True) + skip row + empty amount.
            RawMail(
                "r2c", _at(DEC_25, 1, 20), mb_card_mail(payee="NEW CARD", amount="-25,000 VND")
            ),
            RawMail(
                "r2empty", _at(DEC_25, 1, 25), mb_card_mail(payee="EMPTY AMT", amount="-35,000 VND")
            ),
            RawMail(
                "r2skip", _at(DEC_25, 1, 30), mb_card_mail(payee="TO SKIP", amount="-15,000 VND")
            ),
            RawMail(
                "r2momo",
                _at(DEC_25, 1, 35),
                momo_mail(
                    occurred="2026-12-25 09:35:00",
                    amount="50.000",
                    payee="MoMo List",
                    reference="R2MOMO1",
                    paid_from="MB Bank",
                ),
            ),
        ]
    )
    ma1, ma2, mb1, mb2, mc, mempty, mskip, mmomo = (
        BankMail.objects.get(message_id=mid)
        for mid in ("r2a1", "r2a2", "r2b1", "r2b2", "r2c", "r2empty", "r2skip", "r2momo")
    )

    page = owner.get(ADMIN_REVIEW).content.decode()
    h = _hidden_fields(_form_by_action(page, ADMIN_REVIEW_MAILS))
    assert _selected_value(page, f"target_{ma2.pk}") == f"c:{coffee.pk}"
    assert _input_value(page, f"amount_{mb2.pk}") == "315000"
    assert _is_checked(page, f"remember_{mc.pk}")

    # (A) Change ma1 to "Ăn uống", tick & enter -> unticked ma2 updates from "Cà phê" to "Ăn uống"!
    # (B) Change mb1 to 314600, tick & enter -> unticked mb2 updates from 315000 to 314600!
    post_ab = {
        f"pick_{ma1.pk}": "1",
        f"state_{ma1.pk}": h[f"state_{ma1.pk}"],
        f"amount_{ma1.pk}": "45000",
        f"target_{ma1.pk}": f"c:{food.pk}",
        f"state_{ma2.pk}": h[f"state_{ma2.pk}"],
        f"amount_{ma2.pk}": "45000",
        f"target_{ma2.pk}": f"c:{coffee.pk}",  # untouched old suggestion
        f"pick_{mb1.pk}": "1",
        f"state_{mb1.pk}": h[f"state_{mb1.pk}"],
        f"amount_{mb1.pk}": "314600",
        f"target_{mb1.pk}": f"c:{food.pk}",
        f"remember_{mb1.pk}": "1",
        f"state_{mb2.pk}": h[f"state_{mb2.pk}"],
        f"amount_{mb2.pk}": "315000",  # untouched old estimate
        f"target_{mb2.pk}": f"c:{food.pk}",
        f"remember_{mb2.pk}": "1",
    }
    resp_ab = owner.post(ADMIN_REVIEW_MAILS, post_ab)
    assert resp_ab.status_code == 200
    html_ab = resp_ab.content.decode()
    assert _selected_value(html_ab, f"target_{ma2.pk}") == f"c:{food.pk}"
    assert _input_value(html_ab, f"amount_{mb2.pk}") == "314600"

    # (C) Untick remember on mc (no "Ghi là"), empty amount on mempty, pick wallet on mmomo,
    #     and press "Bỏ qua" on mskip -> all three user edits survive!
    h2 = _hidden_fields(_form_by_action(html_ab, ADMIN_REVIEW_MAILS))
    post_c = {
        f"state_{mc.pk}": h2[f"state_{mc.pk}"],
        f"amount_{mc.pk}": "25000",
        f"target_{mc.pk}": "",
        # remember_<mc> omitted -> user unticked it!
        f"state_{mempty.pk}": h2[f"state_{mempty.pk}"],
        f"amount_{mempty.pk}": "",  # user emptied the box!
        f"target_{mempty.pk}": "",
        f"remember_{mempty.pk}": "1",
        f"state_{mmomo.pk}": h2[f"state_{mmomo.pk}"],
        f"wallet_{mmomo.pk}": str(w_vnd.pk),  # wallet chosen from list
        f"target_{mmomo.pk}": "",
        f"remember_{mmomo.pk}": "1",
        f"state_{mskip.pk}": h2[f"state_{mskip.pk}"],
        f"amount_{mskip.pk}": "15000",
        f"target_{mskip.pk}": "",
        f"remember_{mskip.pk}": "1",
    }
    resp_c = owner.post(f"{ADMIN_REVIEW_MAILS}{mskip.pk}/skip/", post_c)
    assert resp_c.status_code == 200
    html_c = resp_c.content.decode()
    assert "Đã bỏ qua thư này." in html_c
    assert not _is_checked(html_c, f"remember_{mc.pk}")
    assert _input_value(html_c, f"amount_{mempty.pk}") == ""
    assert _selected_value(html_c, f"wallet_{mmomo.pk}") == str(w_vnd.pk)


def test_round_2_finding_3_review_script_registers_beforeunload(owner: Client) -> None:
    from pathlib import Path

    page = owner.get(ADMIN_REVIEW).content.decode()
    assert "finance/ledger-review.js" in page
    script_path = Path(__file__).resolve().parents[1] / "static" / "finance" / "ledger-review.js"
    script = script_path.read_text(encoding="utf-8")
    assert "beforeunload" in script
    assert "event.preventDefault()" in script
    assert "submit" in script


def test_round_3_finding_1_prefilled_hidden_field_for_mail_and_check(
    owner: Client,
) -> None:
    w_vnd = make_wallet("MB VND", opened_on=START, opening_balance="500000", mail_tails="4321")
    w_vnd2 = make_wallet("Ví VND 2", opened_on=START, opening_balance="500000")
    w_usd = make_wallet(
        "Ví USD", currency_id=currency_id("USD"), opened_on=START, opening_balance="100"
    )
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    # Seed estimate 315000 VND for 12.00 USD at USD SHOP.
    _take(
        [
            RawMail(
                "r3seed",
                _at(DEC_25, 0, 10),
                mb_card_mail(amount="-12.00 USD", payee="USD SHOP", card="400000....4321"),
            ),
            RawMail(
                "r3a",
                _at(DEC_25, 1, 0),
                mb_card_mail(amount="-12.00 USD", payee="USD SHOP", card="400000....4321"),
            ),
            RawMail(
                "r3b",
                _at(DEC_25, 1, 5),
                mb_card_mail(amount="-12.00 USD", payee="USD SHOP", card="400000....4321"),
            ),
            RawMail(
                "r3c",
                _at(DEC_25, 1, 10),
                mb_card_mail(amount="-12.00 USD", payee="USD SHOP", card="400000....4321"),
            ),
        ]
    )
    seed_entry = services.enter_mail(
        BankMail.objects.get(message_id="r3seed").pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        values={"flow": LedgerFlow.EXPENSE, "category": food.pk, "amount": "315000"},
        remember=True,
    )
    ma, mb, mc = (BankMail.objects.get(message_id=mid) for mid in ("r3a", "r3b", "r3c"))

    # 1. Open "Sửa rồi ghi" of A -> prefilled 315000 VND carried in hidden field.
    tok_a = mail_reads.waiting_row_state(ma.pk, mode=PUBLIC)
    assert tok_a is not None
    url_a = f"{ADMIN_LEDGER}add/?mail={ma.pk}&state={tok_a}"
    html_a = owner.get(url_a).content.decode()
    assert _input_value(html_a, "amount") == "315000"
    hidden_a = _hidden_fields(html_a)
    assert hidden_a.get("pv_prefilled") == "315000 VND"

    # Also open C now while estimate is 315000 VND.
    tok_c = mail_reads.waiting_row_state(mc.pk, mode=PUBLIC)
    assert tok_c is not None
    url_c = f"{ADMIN_LEDGER}add/?mail={mc.pk}&state={tok_c}"
    hidden_c = _hidden_fields(owner.get(url_c).content.decode())
    assert hidden_c.get("pv_prefilled") == "315000 VND"

    # Enter B with 314600 in another tab -> live estimate is now 314600.
    entry_b = services.enter_mail(
        mb.pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        values={"flow": LedgerFlow.EXPENSE, "category": food.pk, "amount": "314600"},
        remember=True,
    )

    # Submit A with only Ví changed to USD -> must compare against posted 315000 VND, not 314600!
    bad_a = owner.post(
        url_a,
        {
            **hidden_a,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "315000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "A đổi ví",
        },
    )
    assert bad_a.status_code == 200
    assert (
        "App điền 315 000 VND, còn ví này dùng USD: nhập số tiền của ví này."
        in bad_a.content.decode()
    )
    assert not LedgerEntry.objects.filter(mail=ma).exists()

    # 2. Form shown again after another error (bad date) keeps pv_prefilled;
    #    even after all estimate entries are deleted, resending with USD wallet still refuses!
    other_err = owner.post(
        url_a,
        {
            **hidden_a,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_vnd.pk),
            "amount": "315000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": "not-a-date",
            "note": "lỗi ngày",
        },
    )
    assert other_err.status_code == 200
    err_hidden = _hidden_fields(other_err.content.decode())
    assert err_hidden.get("pv_prefilled") == "315000 VND"

    services.delete_ledger_entry(seed_entry.pk, mode=PUBLIC)
    services.delete_ledger_entry(entry_b.pk, mode=PUBLIC)

    bad_a_again = owner.post(
        url_a,
        {
            **err_hidden,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "315000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "gửi lại sau lỗi",
        },
    )
    assert bad_a_again.status_code == 200
    assert (
        "App điền 315 000 VND, còn ví này dùng USD: nhập số tiền của ví này."
        in bad_a_again.content.decode()
    )
    assert not LedgerEntry.objects.filter(mail=ma).exists()

    # 3. C opened with 315000 before estimate entries were deleted -> still refused!
    bad_c = owner.post(
        url_c,
        {
            **hidden_c,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "315000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "C mất ước tính",
        },
    )
    assert bad_c.status_code == 200
    assert (
        "App điền 315 000 VND, còn ví này dùng USD: nhập số tiền của ví này."
        in bad_c.content.decode()
    )
    assert not LedgerEntry.objects.filter(mail=mc).exists()

    # 4. Odd/missing pv_prefilled treated as nothing filled in, while mail's own check still runs!
    for odd in (None, "", "garbage", "315000 NOPE"):
        payload_odd = {
            **{k: v for k, v in hidden_c.items() if k != "pv_prefilled"},
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_vnd.pk),
            "amount": "12",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "số thư gốc",
        }
        if odd is not None:
            payload_odd["pv_prefilled"] = odd
        odd_resp = owner.post(url_c, payload_odd)
        assert odd_resp.status_code == 200
        assert (
            "Thư ghi 12.00 USD, còn ví này dùng VND: nhập số tiền ví đã trừ."
            in odd_resp.content.decode()
        )
    assert not LedgerEntry.objects.filter(mail=mc).exists()

    # 5. Difference of a check with a wallet of another currency -> refused; same currency -> OK!
    chk = services.create_wallet_check(
        w_vnd.pk,
        mode=PUBLIC,
        now=vault.clock.now(),
        balance="463000",
        checked_on=DEC_25,
    )
    chk_url = f"{ADMIN_LEDGER}add/?check={chk.pk}"
    chk_html = owner.get(chk_url).content.decode()
    assert _input_value(chk_html, "amount") == "37000"
    chk_hidden = _hidden_fields(chk_html)
    assert chk_hidden.get("pv_prefilled") == "37000 VND"

    bad_chk = owner.post(
        chk_url,
        {
            **chk_hidden,
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_usd.pk),
            "amount": "37000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "đối chiếu đổi USD",
        },
    )
    assert bad_chk.status_code == 200
    assert (
        "App điền 37 000 VND, còn ví này dùng USD: nhập số tiền của ví này."
        in bad_chk.content.decode()
    )
    assert not LedgerEntry.objects.filter(note="đối chiếu đổi USD").exists()

    # Same currency (another VND wallet, or check's own VND wallet) -> stored as before.
    ok_chk = owner.post(
        chk_url,
        {
            **_hidden_fields(bad_chk.content.decode()),
            "flow": LedgerFlow.EXPENSE,
            "wallet": str(w_vnd2.pk),
            "amount": "37000",
            "category": str(food.pk),
            "to_wallet": "",
            "to_amount": "",
            "occurred_on": DEC_25.isoformat(),
            "note": "đối chiếu cùng VND",
        },
    )
    assert ok_chk.status_code == 302
    assert LedgerEntry.objects.get(note="đối chiếu cùng VND").amount == 37_000


def test_round_3_finding_2_privacy_lock_and_idle_leave_bypass_beforeunload(
    owner: Client,
) -> None:
    from pathlib import Path

    unlock(owner)

    page = owner.get(ADMIN_REVIEW).content.decode()
    assert re.search(r'<form[^>]*action="/privacy/lock/"[^>]*data-privacy-lock', page)
    assert "window.pvPrivacyLeaving = true" in page
    assert page.index("window.pvPrivacyLeaving = true") < page.index(
        "window.location.replace(pinPage)"
    )

    script_path = Path(__file__).resolve().parents[1] / "static" / "finance" / "ledger-review.js"
    script = script_path.read_text(encoding="utf-8")
    assert "data-privacy-lock" in script
    assert "pvPrivacyLeaving" in script
    assert "document.addEventListener('submit'" in script
    assert re.search(r"function onEdit\(event\)\s*\{\s*submitting = false;", script)


def test_round_3_finding_3_data_changed_present_after_post_absent_on_get(
    owner: Client,
) -> None:
    from pathlib import Path

    make_wallet("MB VND", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    _take(
        [
            RawMail(
                "r3f3a", _at(DEC_25, 1, 0), mb_card_mail(payee="ROW FIVE", amount="-20,000 VND")
            ),
            RawMail(
                "r3f3b", _at(DEC_25, 1, 5), mb_card_mail(payee="ROW NINE", amount="-30,000 VND")
            ),
        ]
    )
    m5, m9 = (BankMail.objects.get(message_id=mid) for mid in ("r3f3a", "r3f3b"))

    get_page = owner.get(ADMIN_REVIEW).content.decode()
    get_form = _form_by_action(get_page, ADMIN_REVIEW_MAILS)
    assert "data-changed" not in get_form.split(">", 1)[0]

    h = _hidden_fields(get_form)
    post_resp = owner.post(
        f"{ADMIN_REVIEW_MAILS}{m9.pk}/skip/",
        {
            f"state_{m5.pk}": h[f"state_{m5.pk}"],
            f"amount_{m5.pk}": "20000",
            f"target_{m5.pk}": f"c:{food.pk}",
            f"remember_{m5.pk}": "1",
            f"state_{m9.pk}": h[f"state_{m9.pk}"],
            f"amount_{m9.pk}": "30000",
            f"target_{m9.pk}": "",
            f"remember_{m9.pk}": "1",
        },
    )
    assert post_resp.status_code == 200
    post_html = post_resp.content.decode()
    assert _selected_value(post_html, f"target_{m5.pk}") == f"c:{food.pk}"
    post_form = _form_by_action(post_html, ADMIN_REVIEW_MAILS)
    assert "data-changed" in post_form.split(">", 1)[0]

    script_path = Path(__file__).resolve().parents[1] / "static" / "finance" / "ledger-review.js"
    script = script_path.read_text(encoding="utf-8")
    assert "hasAttribute('data-changed')" in script


def test_round_4_finding_1_data_changed_only_when_unsaved_values_remain(
    owner: Client,
) -> None:
    w_vnd = make_wallet("MB VND", opened_on=START, mail_tails="4321")
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    _take(
        [
            RawMail(
                "r4keep",
                _at(DEC_25, 1, 0),
                mb_card_mail(payee="KEEP ROW", amount="-20,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4plain",
                _at(DEC_25, 1, 1),
                mb_card_mail(payee="SKIP PLAIN", amount="-10,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4enter",
                _at(DEC_25, 1, 2),
                mb_card_mail(payee="ENTER ONE", amount="-15,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4tick",
                _at(DEC_25, 1, 3),
                mb_card_mail(payee="SKIP TICK", amount="-11,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4amt",
                _at(DEC_25, 1, 4),
                mb_card_mail(payee="SKIP AMT", amount="-12,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4tgt",
                _at(DEC_25, 1, 5),
                mb_card_mail(payee="SKIP TGT", amount="-13,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4rem",
                _at(DEC_25, 1, 6),
                mb_card_mail(payee="SKIP REM", amount="-14,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4tail",
                _at(DEC_25, 1, 7),
                mb_card_mail(payee="SKIP TAIL", amount="-16,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4skipmomo",
                _at(DEC_25, 1, 8),
                mb_card_mail(payee="SKIP MOMO", amount="-17,000 VND", card="400000....4321"),
            ),
            RawMail(
                "r4momo",
                _at(DEC_25, 1, 9),
                momo_mail(
                    occurred="2026-12-25 08:09:00",
                    amount="50.000",
                    payee="MoMo Wallet List",
                    reference="R4MOMO1",
                    paid_from="MB Bank",
                ),
            ),
            RawMail(
                "r4unk1",
                _at(DEC_25, 1, 10),
                mb_card_mail(payee="UNK ONE", amount="-25,000 VND", card="400000....8888"),
            ),
            RawMail(
                "r4unk2",
                _at(DEC_25, 1, 11),
                mb_card_mail(payee="UNK TWO", amount="-35,000 VND", card="400000....9999"),
            ),
        ]
    )
    by_mid = {
        mid: BankMail.objects.get(message_id=mid)
        for mid in (
            "r4keep",
            "r4plain",
            "r4enter",
            "r4tick",
            "r4amt",
            "r4tgt",
            "r4rem",
            "r4tail",
            "r4skipmomo",
            "r4momo",
            "r4unk1",
            "r4unk2",
        )
    }
    m_keep = by_mid["r4keep"]
    m_momo = by_mid["r4momo"]

    def _has_changed(html: str) -> bool:
        form = _form_by_action(html, ADMIN_REVIEW_MAILS)
        return "data-changed" in form.split(">", 1)[0]

    def _base_post(html: str, *, include_tails: bool = True) -> dict[str, str]:
        form = _form_by_action(html, ADMIN_REVIEW_MAILS)
        hidden = _hidden_fields(form)
        data: dict[str, str] = {}
        for key, val in hidden.items():
            if not key.startswith("state_"):
                continue
            sid = key.removeprefix("state_")
            data[key] = val
            if f'name="amount_{sid}"' in form:
                data[f"amount_{sid}"] = _input_value(form, f"amount_{sid}")
            if f'name="wallet_{sid}"' in form:
                data[f"wallet_{sid}"] = _selected_value(form, f"wallet_{sid}")
            if f'name="target_{sid}"' in form:
                data[f"target_{sid}"] = _selected_value(form, f"target_{sid}")
            if f'name="remember_{sid}"' in form and _is_checked(form, f"remember_{sid}"):
                data[f"remember_{sid}"] = "1"
        if include_tails:
            for tail in ("8888", "9999"):
                if f'name="tail_wallet_{tail}"' in form:
                    data[f"tail_wallet_{tail}"] = ""
        return data

    # 1. Absent on GET.
    get_html = owner.get(ADMIN_REVIEW).content.decode()
    assert not _has_changed(get_html)

    # 2. Absent after a plain skip with nothing typed.
    skip_plain = owner.post(
        f"{ADMIN_REVIEW_MAILS}{by_mid['r4plain'].pk}/skip/", _base_post(get_html)
    )
    assert skip_plain.status_code == 200
    assert not _has_changed(skip_plain.content.decode())

    # 3. Absent after an entry that leaves no typed value on remaining rows.
    enter_data = _base_post(skip_plain.content.decode())
    enter_data[f"pick_{by_mid['r4enter'].pk}"] = "1"
    enter_data[f"target_{by_mid['r4enter'].pk}"] = f"c:{food.pk}"
    entered = owner.post(ADMIN_REVIEW_MAILS, enter_data)
    assert entered.status_code == 200
    assert not _has_changed(entered.content.decode())

    # 4. Present after a skip with a tick on a remaining row.
    tick_data = _base_post(entered.content.decode())
    tick_data[f"pick_{m_keep.pk}"] = "1"
    r_tick = owner.post(f"{ADMIN_REVIEW_MAILS}{by_mid['r4tick'].pk}/skip/", tick_data)
    assert r_tick.status_code == 200
    assert _has_changed(r_tick.content.decode())

    # 5. Present after a skip with a typed amount on an unticked row.
    fresh = owner.get(ADMIN_REVIEW).content.decode()
    amt_data = _base_post(fresh)
    amt_data[f"amount_{m_keep.pk}"] = "21000"
    r_amt = owner.post(f"{ADMIN_REVIEW_MAILS}{by_mid['r4amt'].pk}/skip/", amt_data)
    assert r_amt.status_code == 200
    assert _has_changed(r_amt.content.decode())

    # 6. Present after a skip with a chosen "Ghi là" without a tick.
    fresh = owner.get(ADMIN_REVIEW).content.decode()
    tgt_data = _base_post(fresh)
    tgt_data[f"target_{m_keep.pk}"] = f"c:{food.pk}"
    r_tgt = owner.post(f"{ADMIN_REVIEW_MAILS}{by_mid['r4tgt'].pk}/skip/", tgt_data)
    assert r_tgt.status_code == 200
    assert _has_changed(r_tgt.content.decode())

    # 7. Present after a skip with "Lần sau tự ghi" changed (unticked from default True).
    fresh = owner.get(ADMIN_REVIEW).content.decode()
    rem_data = _base_post(fresh)
    rem_data.pop(f"remember_{m_keep.pk}")
    r_rem = owner.post(f"{ADMIN_REVIEW_MAILS}{by_mid['r4rem'].pk}/skip/", rem_data)
    assert r_rem.status_code == 200
    assert _has_changed(r_rem.content.decode())

    # 8. Present after a skip when a wallet is posted (without a tick) on a MoMo wallet-list row.
    fresh = owner.get(ADMIN_REVIEW).content.decode()
    momo_data = _base_post(fresh)
    momo_data[f"wallet_{m_momo.pk}"] = str(w_vnd.pk)
    r_momo = owner.post(f"{ADMIN_REVIEW_MAILS}{by_mid['r4skipmomo'].pk}/skip/", momo_data)
    assert r_momo.status_code == 200
    assert _selected_value(r_momo.content.decode(), f"wallet_{m_momo.pk}") == str(w_vnd.pk)
    assert _has_changed(r_momo.content.decode())

    # 9. Present after a skip with a wallet chosen for a second unknown number still shown.
    fresh = owner.get(ADMIN_REVIEW).content.decode()
    tail_data = _base_post(fresh)
    tail_data["tail_wallet_9999"] = str(w_vnd.pk)
    r_tail = owner.post(f"{ADMIN_REVIEW_MAILS}{by_mid['r4tail'].pk}/skip/", tail_data)
    assert r_tail.status_code == 200
    assert _has_changed(r_tail.content.decode())

    # Saving tail 8888 while tail 9999 still has a chosen wallet keeps data-changed;
    # saving tail 9999 leaves no unsaved value so data-changed is absent.
    save_8888_data = _base_post(r_tail.content.decode())
    save_8888_data["tail"] = "8888"
    save_8888_data["tail_wallet_8888"] = str(w_vnd.pk)
    save_8888_data["tail_wallet_9999"] = str(w_vnd.pk)
    r_save_8888 = owner.post(ADMIN_REVIEW_TAIL, save_8888_data)
    assert r_save_8888.status_code == 200
    assert _has_changed(r_save_8888.content.decode())

    save_9999_data = _base_post(r_save_8888.content.decode())
    save_9999_data["tail"] = "9999"
    save_9999_data["tail_wallet_9999"] = str(w_vnd.pk)
    r_save_9999 = owner.post(ADMIN_REVIEW_TAIL, save_9999_data)
    assert r_save_9999.status_code == 200
    assert not _has_changed(r_save_9999.content.decode())
