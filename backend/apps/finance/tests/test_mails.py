"""Tests for bank mail keeping, auto-entering, waiting reasons, estimates and actions."""

from __future__ import annotations

import json
import logging
from datetime import UTC, date, datetime, timedelta
from zoneinfo import ZoneInfo

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.finance import checks, displays, mails, services
from apps.finance.adapters import RawMail
from apps.finance.models import (
    BankMail,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    MailState,
    WaitingReason,
    Wallet,
    WalletType,
)
from apps.finance.tests.factories import (
    NOW,
    PRIVATE,
    PUBLIC,
    currency_id,
    make_category,
    make_wallet,
    receive_ledger_entry,
)
from apps.finance.tests.mail_samples import (
    advertising_mail,
    mb_bill_mail,
    mb_card_mail,
    mb_transfer_mail,
    momo_mail,
)
from apps.sync.models import Conflict, ConflictKind
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import derived_id, made_at
from tests.helpers import make_owner_client

pytestmark = pytest.mark.django_db

VN = ZoneInfo("Asia/Ho_Chi_Minh")
MAILBOX = "a" * 64
START = date(2025, 1, 1)
AT_DEC_25 = datetime(2026, 12, 25, 10, 0, 0, tzinfo=UTC)
FORMAT = "application/json"


def _raw(
    message_id: str,
    data: bytes,
    *,
    sent_at: datetime = AT_DEC_25,
) -> RawMail:
    return RawMail(message_id=message_id, sent_at=sent_at, data=data)


def _setup_wallets_and_cats() -> tuple[Wallet, Wallet, Wallet, Category, Category]:
    bank = make_wallet(
        "Ngân hàng MB",
        wallet_type=WalletType.BANK,
        opened_on=START,
        opening_balance="10000000",
        mail_tails="6789, 4321",
    )
    momo = make_wallet(
        "Ví MoMo",
        wallet_type=WalletType.E_WALLET,
        opened_on=START,
        opening_balance="5000000",
        mail_tails="momo",
    )
    usd = make_wallet(
        "Ví USD",
        wallet_type=WalletType.SAVINGS,
        currency_id=currency_id("USD"),
        opened_on=START,
        opening_balance="1000.00",
    )
    coffee = make_category("Cà phê", flow=CategoryFlow.EXPENSE)
    food = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    return bank, momo, usd, coffee, food


# --- derived_id -----------------------------------------------------------------------


def test_derived_id_embeds_utc_milliseconds_and_is_deterministic() -> None:
    at_vn = datetime(2026, 12, 25, 11, 0, 5, 123000, tzinfo=VN)
    at_utc = at_vn.astimezone(UTC)
    first = derived_id(at_vn, "msg-1:0")
    second = derived_id(at_utc, "msg-1:0")
    other_round = derived_id(at_vn, "msg-1:1")
    assert first == second
    assert first.version == 7
    assert made_at(first) == at_utc
    assert other_round != first
    assert made_at(other_round) == at_utc
    with pytest.raises(ValueError, match="aware"):
        derived_id(datetime(2026, 12, 25, 11, 0, 0), "msg-1:0")


# --- Wallet mail_tails & /api/wallets & LedgerEntry remember --------------------------


def test_wallet_mail_tails_validation_normalization_and_api() -> None:
    assert services.InvalidMailTails.public_message == (
        "Ghi 4 số cuối, cách nhau bằng dấu phẩy, ví dụ: 6789, 4321; ví MoMo ghi momo."
    )
    wallet = make_wallet("Ví thẻ", mail_tails=" 6789, 4321 , 6789 , MOMO , 4321 ")
    assert wallet.mail_tails == "6789, 4321, momo"

    for bad in ("123", "12345", "abcd", "6789,", ",6789", "6789,,4321", "6789 4321", "١٢٣٤"):
        with pytest.raises(services.InvalidMailTails):
            make_wallet(f"Bad {bad}", mail_tails=bad)

    updated = services.update_wallet(
        wallet.pk, mode=PUBLIC, now=NOW, changes={"mail_tails": "  momo, 1111, momo "}
    )
    assert updated.mail_tails == "momo, 1111"

    client = make_owner_client()
    created = client.post(
        "/api/wallets",
        {
            "names": [{"text": "Ví API mẫu", "language": "vi"}],
            "wallet_type": "bank",
            "currency": str(currency_id("VND")),
            "opening_balance": "100000",
            "mail_tails": " 9876 , 5432 , 9876 , MoMo ",
        },
        content_type=FORMAT,
    )
    assert created.status_code == 201
    assert created.json()["mail_tails"] == "9876, 5432, momo"
    wid = created.json()["id"]
    listed = client.get("/api/wallets").json()
    by_id = {row["id"]: row for row in listed}
    assert by_id[wid]["mail_tails"] == "9876, 5432, momo"

    patched = client.patch(f"/api/wallets/{wid}", {"mail_tails": "0001, 0002"}, content_type=FORMAT)
    assert patched.status_code == 200
    assert patched.json()["mail_tails"] == "0001, 0002"

    bad_resp = client.patch(f"/api/wallets/{wid}", {"mail_tails": "123"}, content_type=FORMAT)
    assert bad_resp.status_code == 400
    assert bad_resp.json() == {"detail": services.InvalidMailTails.public_message}


def test_update_ledger_entry_allows_remember_only_with_mail() -> None:
    bank, _, _, coffee, _ = _setup_wallets_and_cats()
    manual = services.create_ledger_entry(
        mode=PUBLIC,
        now=AT_DEC_25,
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=coffee.pk,
        amount="45000",
        occurred_on=date(2026, 12, 25),
    )
    for flag in (True, False):
        with pytest.raises(services.InvalidLedgerValue):
            services.update_ledger_entry(
                manual.pk, mode=PUBLIC, now=AT_DEC_25, changes={"remember": flag}
            )

    services.take_mails(
        [_raw("msg001", mb_card_mail(payee="HIGHLANDS COFFEE"))],
        mailbox=MAILBOX,
        now=AT_DEC_25,
    )
    mail = BankMail.objects.get(message_id="msg001")
    entry = services.enter_mail(
        mail.pk,
        mode=PUBLIC,
        now=AT_DEC_25,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=False,
        expected_state=None,
    )
    assert entry.remember is False
    assert entry.source == LedgerSource.MAIL
    assert entry.mail_id == mail.pk

    toggled = services.update_ledger_entry(
        entry.pk, mode=PUBLIC, now=AT_DEC_25, changes={"remember": True}
    )
    assert toggled.remember is True
    off = services.update_ledger_entry(
        entry.pk, mode=PUBLIC, now=AT_DEC_25, changes={"remember": False}
    )
    assert off.remember is False


# --- 1. Entered at once, last_choice, waiting reasons & priority order ----------------


def test_first_coffee_waits_second_enters_at_once_and_follows_newest_changes() -> None:
    bank, momo, _, coffee, food = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    t3 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)
    t4 = datetime(2026, 12, 25, 4, 0, tzinfo=UTC)

    taken1 = services.take_mails(
        [
            _raw(
                "m1",
                mb_card_mail(occurred="2026-12-25 08:00:00", payee="HIGHLANDS COFFEE"),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    assert taken1 == services.TakenMails(entered=0, waiting=1)
    assert mails.count_waiting_mails(mode=PUBLIC) == 1
    assert mails.waiting_by_wallet(mode=PUBLIC) == {bank.pk: 1}

    waiting = mails.waiting_rows(mode=PUBLIC)
    assert waiting.total == 1
    [row1] = waiting.rows
    assert row1.wallet is not None
    assert row1.wallet.pk == bank.pk
    assert row1.reason is None
    assert row1.remember is True  # card mail starts ticked
    assert row1.amount == 45000

    e1 = services.enter_mail(
        row1.mail.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=row1.state,
    )
    assert (e1.category_id, e1.amount, e1.note, e1.source, e1.remember) == (
        coffee.pk,
        45000,
        "HIGHLANDS COFFEE",
        LedgerSource.MAIL,
        True,
    )

    # Second coffee enters automatically with the same category!
    taken2 = services.take_mails(
        [
            _raw(
                "m2",
                mb_card_mail(occurred="2026-12-25 09:00:00", payee="highlands  coffee"),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    assert taken2 == services.TakenMails(entered=1, waiting=0)
    m2 = BankMail.objects.get(message_id="m2")
    e2 = LedgerEntry.objects.get(mail=m2)
    assert (e2.category_id, e2.wallet_id, e2.amount, e2.remember) == (
        coffee.pk,
        bank.pk,
        45000,
        True,
    )

    # Changing the OLDER transaction (e1) changes nothing for m3.
    services.update_ledger_entry(e1.pk, mode=PUBLIC, now=t2, changes={"category": food.pk})
    taken3 = services.take_mails(
        [
            _raw(
                "m3",
                mb_card_mail(occurred="2026-12-25 10:00:00", payee="HIGHLANDS COFFEE"),
                sent_at=t3,
            )
        ],
        mailbox=MAILBOX,
        now=t3,
    )
    assert taken3 == services.TakenMails(entered=1, waiting=0)
    e3 = LedgerEntry.objects.get(mail__message_id="m3")
    assert e3.category_id == coffee.pk

    # Changing the NEWEST transaction (e3) makes m4 follow the new choice (even a transfer!).
    services.update_ledger_entry(
        e3.pk,
        mode=PUBLIC,
        now=t3,
        changes={
            "flow": LedgerFlow.TRANSFER,
            "category": None,
            "to_wallet": momo.pk,
            "to_amount": "45000",
        },
    )
    taken4 = services.take_mails(
        [
            _raw(
                "m4",
                mb_card_mail(occurred="2026-12-25 11:00:00", payee="HIGHLANDS COFFEE"),
                sent_at=t4,
            )
        ],
        mailbox=MAILBOX,
        now=t4,
    )
    assert taken4 == services.TakenMails(entered=1, waiting=0)
    e4 = LedgerEntry.objects.get(mail__message_id="m4")
    assert (e4.flow, e4.category_id, e4.to_wallet_id, e4.to_amount) == (
        LedgerFlow.TRANSFER,
        None,
        momo.pk,
        45000,
    )


@pytest.mark.parametrize(
    "break_newest",
    ["skipped", "deleted", "income", "no_tick", "mail_conflict", "entry_conflict"],
)
def test_newest_broken_does_not_fall_back_to_older_remembered_mail(break_newest: str) -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    income_cat = make_category("Hoàn tiền", flow=CategoryFlow.INCOME)
    t1 = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    t3 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)

    # Older mail m1 is remembered with coffee.
    services.take_mails(
        [_raw("m1", mb_card_mail(occurred="2026-12-25 08:00:00", payee="TIEM CA PHE"), sent_at=t1)],
        mailbox=MAILBOX,
        now=t1,
    )
    m1 = BankMail.objects.get(message_id="m1")
    services.enter_mail(
        m1.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    # Newer mail m2 enters automatically (or is skipped/broken below).
    services.take_mails(
        [_raw("m2", mb_card_mail(occurred="2026-12-25 09:00:00", payee="TIEM CA PHE"), sent_at=t2)],
        mailbox=MAILBOX,
        now=t2,
    )
    m2 = BankMail.objects.get(message_id="m2")
    e2 = LedgerEntry.objects.get(mail=m2)

    if break_newest == "skipped":
        services.delete_ledger_entry(e2.pk, mode=PUBLIC)
        services.reopen_mail(m2.pk, mode=PUBLIC)
        services.skip_mail(m2.pk, mode=PUBLIC)
    elif break_newest == "deleted":
        services.delete_ledger_entry(e2.pk, mode=PUBLIC)
    elif break_newest == "income":
        services.update_ledger_entry(
            e2.pk,
            mode=PUBLIC,
            now=t2,
            changes={"flow": LedgerFlow.INCOME, "category": income_cat.pk},
        )
    elif break_newest == "no_tick":
        services.update_ledger_entry(e2.pk, mode=PUBLIC, now=t2, changes={"remember": False})
    elif break_newest == "mail_conflict":
        Conflict.objects.create(
            entity="finance.bankmail",
            entity_id=m2.pk,
            kind=ConflictKind.BOTH_EDITED,
            machine="laptop",
            sequence=1,
            incoming='{"record": null}',
            detected_at=t2,
        )
    elif break_newest == "entry_conflict":
        Conflict.objects.create(
            entity="finance.ledgerentry",
            entity_id=e2.pk,
            kind=ConflictKind.BOTH_EDITED,
            machine="laptop",
            sequence=1,
            incoming='{"record": null}',
            detected_at=t2,
        )

    taken3 = services.take_mails(
        [_raw("m3", mb_card_mail(occurred="2026-12-25 10:00:00", payee="TIEM CA PHE"), sent_at=t3)],
        mailbox=MAILBOX,
        now=t3,
    )
    assert taken3 == services.TakenMails(entered=0, waiting=1)
    [row] = mails.waiting_rows(mode=PUBLIC).rows
    assert row.mail.message_id == "m3"
    if break_newest == "no_tick":
        # Known without the tick: target is prefilled, tick starts empty!
        assert row.target is not None
        assert row.target.category_id == coffee.pk
        assert row.remember is False
    else:
        assert row.target is None


def test_every_waiting_reason_and_priority_order_and_display_texts() -> None:
    bank, momo, usd, coffee, _ = _setup_wallets_and_cats()
    # Make TIEM CA PHE remembered on `bank`.
    t0 = datetime(2026, 12, 24, 1, 0, tzinfo=UTC)
    services.take_mails(
        [
            _raw(
                "seed1",
                mb_card_mail(occurred="2026-12-24 08:00:00", payee="TIEM CA PHE"),
                sent_at=t0,
            )
        ],
        mailbox=MAILBOX,
        now=t0,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="seed1").pk,
        mode=PUBLIC,
        now=t0,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    # 1. Foreign amount waits.
    t1 = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
    services.take_mails(
        [
            _raw(
                "foreign1",
                mb_card_mail(
                    occurred="2026-12-25 08:00:00", amount="-12.34 USD", payee="TIEM CA PHE"
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_foreign = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "foreign1"
    )
    assert row_foreign.reason is WaitingReason.FOREIGN_AMOUNT
    assert row_foreign.amount is None
    assert displays.waiting_reason_text(row_foreign) == "Nhập số tiền ngân hàng đã trừ."

    # 2. Before wallet start waits.
    late_wallet = make_wallet(
        "Ví mới mở",
        now=datetime(2026, 12, 26, 2, 0, tzinfo=UTC),
        opened_on=date(2026, 12, 26),
        opening_balance="1000000",
        mail_tails="5555",
    )
    services.take_mails(
        [
            _raw(
                "before1",
                mb_card_mail(
                    occurred="2026-12-25 08:00:00", card="400000....5555", payee="TIEM CA PHE"
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_before = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "before1"
    )
    assert row_before.reason is WaitingReason.BEFORE_WALLET_START
    assert row_before.wallet is not None
    assert row_before.wallet.pk == late_wallet.pk
    assert displays.waiting_reason_text(row_before) == (
        "Trước ngày bắt đầu của ví: số dư đầu có thể đã tính khoản này. Đúng vậy thì bấm “Bỏ qua”."
    )

    # 3. Closed wallet (single closed wallet with tail) waits with WalletClosed text.
    closed_w = make_wallet("Ví đóng", opened_on=START, mail_tails="7777")
    services.update_wallet(closed_w.pk, mode=PUBLIC, now=t1, changes={"closed": True})
    services.take_mails(
        [
            _raw(
                "closed1",
                mb_card_mail(
                    occurred="2026-12-25 08:05:00", card="400000....7777", payee="TIEM CA PHE"
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_closed = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "closed1"
    )
    assert row_closed.reason is WaitingReason.CLOSED_WALLET
    assert row_closed.wallet is None
    assert displays.waiting_reason_text(row_closed) == services.WalletClosed.public_message

    # 4. Tail on two wallets (1 open + 1 closed): closed counts as one of two, not in list.
    open_shared = make_wallet("Ví mở chung", opened_on=START, mail_tails="8888")
    closed_shared = make_wallet("Ví đóng chung", opened_on=START, mail_tails="8888")
    services.update_wallet(closed_shared.pk, mode=PUBLIC, now=t1, changes={"closed": True})
    services.take_mails(
        [
            _raw(
                "shared1",
                mb_card_mail(
                    occurred="2026-12-25 08:06:00", card="400000....8888", payee="TIEM CA PHE"
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_shared = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "shared1"
    )
    assert row_shared.reason is WaitingReason.SHARED_TAIL
    assert row_shared.wallet is None
    assert [w.pk for w in row_shared.wallets] == [open_shared.pk]
    assert displays.waiting_reason_text(row_shared) == "Hai ví cùng số cuối này: chọn ví."

    # Choosing USD wallet on a VND mail without typing an amount raises MailOtherCurrency.
    with pytest.raises(services.MailOtherCurrency) as cur_exc:
        services.enter_mail(
            row_shared.mail.pk,
            mode=PUBLIC,
            now=t1,
            values={"flow": LedgerFlow.EXPENSE, "wallet": usd.pk, "category": coffee.pk},
            remember=False,
            expected_state=row_shared.state,
        )
    assert cur_exc.value.public_message == (
        "Ví này dùng USD, còn thư ghi VND: bấm “Sửa rồi ghi” để nhập số tiền ví đã trừ."
    )

    # 5. Unknown tail waits, and set_mail_tail assigns it (only once!).
    services.take_mails(
        [
            _raw(
                "unk1",
                mb_card_mail(
                    occurred="2026-12-25 08:07:00", card="400000....9191", payee="TIEM CA PHE"
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_unk = next(r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "unk1")
    assert row_unk.reason is WaitingReason.UNKNOWN_TAIL
    assert displays.waiting_reason_text(row_unk) == "Chọn ví cho số cuối 9191 ở trên trước."

    assigned = services.set_mail_tail(bank.pk, "9191", mode=PUBLIC, now=t1)
    assert "9191" in assigned.mail_tails
    # Calling set_mail_tail again raises MailChangedMeanwhile.
    with pytest.raises(services.MailChangedMeanwhile):
        services.set_mail_tail(bank.pk, "9191", mode=PUBLIC, now=t1)
    # Closed wallet's tail or nonexistent tail raises MailChangedMeanwhile.
    with pytest.raises(services.MailChangedMeanwhile):
        services.set_mail_tail(bank.pk, "7777", mode=PUBLIC, now=t1)
    with pytest.raises(services.MailChangedMeanwhile):
        services.set_mail_tail(bank.pk, "0000", mode=PUBLIC, now=t1)

    # 6. MoMo paid from a bank waits with MOMO_OTHER_SOURCE and open wallets list.
    services.take_mails(
        [
            _raw(
                "momobank",
                momo_mail(
                    occurred="2026-12-25 08:10:00",
                    amount="65.000",
                    payee="Cửa hàng MoMo",
                    reference="MOMO100",
                    paid_from="MB Bank",
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_momo_bank = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "momobank"
    )
    assert row_momo_bank.reason is WaitingReason.MOMO_OTHER_SOURCE
    assert bank.pk in [w.pk for w in row_momo_bank.wallets]
    assert closed_w.pk not in [w.pk for w in row_momo_bank.wallets]
    assert displays.waiting_reason_text(row_momo_bank) == (
        "Trả bằng “MB Bank”, không phải Ví MoMo: chọn ví. "
        "MB cũng báo khoản này thì chỉ ghi một thư."
    )

    # 7. check_failed waits, forces remember=False, and its unknown tail is NOT asked about.
    services.take_mails(
        [
            _raw(
                "baddmarc",
                mb_card_mail(
                    occurred="2026-12-25 08:12:00",
                    card="400000....2468",
                    payee="TIEM CA PHE",
                    auth_results=None,
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_bad = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "baddmarc"
    )
    assert row_bad.reason is WaitingReason.CHECK_FAILED
    assert row_bad.remember is False
    assert displays.waiting_reason_text(row_bad) == (
        "Không chắc thư này do ngân hàng gửi. Mở thư kiểm tra trước khi ghi."
    )
    with pytest.raises(services.MailChangedMeanwhile):
        services.set_mail_tail(bank.pk, "2468", mode=PUBLIC, now=t1)
    bad_entry = services.enter_mail(
        row_bad.mail.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "wallet": bank.pk, "category": coffee.pk},
        remember=True,
        expected_state=row_bad.state,
    )
    assert bad_entry.remember is False

    # 8. NOT_READ waits and shows its day of sending (Vietnam local date).
    sent_vn_dec26 = datetime(2026, 12, 25, 18, 30, tzinfo=UTC)  # 01:30 on 26/12/2026 in VN
    services.take_mails(
        [_raw("unreadable", mb_card_mail(amount="-0 VND"), sent_at=sent_vn_dec26)],
        mailbox=MAILBOX,
        now=sent_vn_dec26,
    )
    row_nr = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "unreadable"
    )
    assert row_nr.reason is WaitingReason.NOT_READ
    assert row_nr.day == date(2026, 12, 26)
    assert displays.waiting_reason_text(row_nr) == (
        "App không đọc được thư này. Bấm “Mở thư”, rồi “Sửa rồi ghi” để tự điền, hoặc “Bỏ qua”."
    )

    # 9. Two reasons at once: the FIRST in spec order wins!
    # BEFORE_WALLET_START + FOREIGN_AMOUNT -> BEFORE_WALLET_START wins.
    services.take_mails(
        [
            _raw(
                "tworeasons",
                mb_card_mail(
                    occurred="2026-12-25 08:20:00",
                    amount="-12.34 USD",
                    card="400000....5555",
                    payee="TIEM CA PHE",
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_two = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "tworeasons"
    )
    assert row_two.reason is WaitingReason.BEFORE_WALLET_START

    # CHECK_FAILED + BEFORE_WALLET_START + FOREIGN_AMOUNT -> CHECK_FAILED wins.
    services.take_mails(
        [
            _raw(
                "threereasons",
                mb_card_mail(
                    occurred="2026-12-25 08:21:00",
                    amount="-12.34 USD",
                    card="400000....5555",
                    payee="TIEM CA PHE",
                    auth_results=None,
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_three = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "threereasons"
    )
    assert row_three.reason is WaitingReason.CHECK_FAILED
    assert momo.pk is not None


def test_announced_before_in_all_three_ways_and_empty_reference_never_matches() -> None:
    bank, momo, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)

    # Seed remembered payees for transfer & card.
    services.take_mails(
        [
            _raw(
                "seedtr",
                mb_transfer_mail(
                    occurred="24-12-2026 08:00:00",
                    reference="FT_SEED",
                    payee="NGUYEN VAN A - 0000111122",
                ),
                sent_at=t1 - timedelta(days=1),
            ),
            _raw(
                "seedcard",
                mb_card_mail(occurred="2026-12-24 08:00:00", payee="TIEM CA PHE"),
                sent_at=t1 - timedelta(days=1),
            ),
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    for mid in ("seedtr", "seedcard"):
        services.enter_mail(
            BankMail.objects.get(message_id=mid).pk,
            mode=PUBLIC,
            now=t1,
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
            remember=True,
            expected_state=None,
        )

    # Way 1: Same kind + same reference (MB transfer).
    res1 = services.take_mails(
        [
            _raw(
                "tra",
                mb_transfer_mail(
                    occurred="25-12-2026 09:00:00",
                    reference="FT_DUP_1",
                    payee="NGUYEN VAN A - 0000111122",
                ),
                sent_at=t1,
            ),
            _raw(
                "trb",
                mb_transfer_mail(
                    occurred="25-12-2026 09:00:00",
                    reference="FT_DUP_1",
                    payee="NGUYEN VAN A - 0000111122",
                ),
                sent_at=t2,
            ),
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    assert res1 == services.TakenMails(entered=1, waiting=1)
    row_tr_b = next(r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "trb")
    assert row_tr_b.reason is WaitingReason.ANNOUNCED_BEFORE
    assert row_tr_b.announced_before == date(2026, 12, 25)
    assert displays.waiting_reason_text(row_tr_b) == (
        "Có thể khoản này đã được báo ở thư ngày 25/12/2026. Trùng thì bấm “Bỏ qua”."
    )

    # Way 2: Card mail — same card, time to the second, amount and payee.
    # 1 second apart is NOT a match (auto-enters); exact same second IS a match (waits).
    res2 = services.take_mails(
        [
            _raw(
                "carda",
                mb_card_mail(occurred="2026-12-25 09:30:00", payee="TIEM CA PHE"),
                sent_at=t1,
            ),
            _raw(
                "cardnextsec",
                mb_card_mail(occurred="2026-12-25 09:30:01", payee="TIEM CA PHE"),
                sent_at=t1 + timedelta(seconds=1),
            ),
            _raw(
                "carddup",
                mb_card_mail(occurred="2026-12-25 09:30:00", payee="TIEM CA PHE"),
                sent_at=t2,
            ),
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    assert res2 == services.TakenMails(entered=2, waiting=1)
    row_card_dup = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "carddup"
    )
    assert row_card_dup.reason is WaitingReason.ANNOUNCED_BEFORE
    assert row_card_dup.announced_before == date(2026, 12, 25)
    # Empty reference on carda and cardnextsec did NOT falsely match!
    assert (
        mails.announced_before(BankMail.objects.get(message_id="cardnextsec"), mode=PUBLIC) is None
    )

    # Way 3: MB mail of same day, amount and wallet as an entered MoMo "paid from elsewhere".
    # Before the MoMo mail is entered, it must NOT trigger announced_before on the MB mail.
    services.take_mails(
        [
            _raw(
                "momoext",
                momo_mail(
                    occurred="2026-12-25 14:20:00",
                    amount="65.000",
                    payee="Cửa hàng MoMo",
                    reference="MOMO_EXT_1",
                    paid_from="MB Bank",
                ),
                sent_at=t1,
            ),
            _raw(
                "mbunentered",
                mb_transfer_mail(
                    occurred="25-12-2026 14:20:03",
                    amount="(VND) 65,000.00",
                    reference="FT_UNIQUE_98",
                    payee="NGUOI MOI - 0000777788",
                ),
                sent_at=t1 + timedelta(seconds=5),
            ),
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    mb_unentered = BankMail.objects.get(message_id="mbunentered")
    assert mails.announced_before(mb_unentered, mode=PUBLIC) is None

    momo_ext = BankMail.objects.get(message_id="momoext")
    services.enter_mail(
        momo_ext.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "wallet": bank.pk, "category": coffee.pk},
        remember=False,
        expected_state=None,
    )
    res3 = services.take_mails(
        [
            _raw(
                "mbsamepay",
                mb_transfer_mail(
                    occurred="25-12-2026 14:20:05",
                    amount="(VND) 65,000.00",
                    reference="FT_UNIQUE_99",
                    payee="NGUYEN VAN A - 0000111122",
                ),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    assert res3 == services.TakenMails(entered=0, waiting=1)
    row_mb = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "mbsamepay"
    )
    assert row_mb.reason is WaitingReason.ANNOUNCED_BEFORE
    assert row_mb.announced_before == date(2026, 12, 25)

    # Earlier notice arriving AFTER a later notice was entered and deleted (or skipped) must wait
    # even when another payment of the same shop was entered and remembered in between.
    # Transfer (reference) case:
    services.take_mails(
        [
            _raw(
                "reflater",
                mb_transfer_mail(
                    occurred="25-12-2026 16:00:00",
                    reference="FT_LATER_DEL",
                    payee="NGUYEN VAN A - 0000111122",
                ),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    ref_later_entry = LedgerEntry.objects.get(mail__message_id="reflater")
    services.delete_ledger_entry(ref_later_entry.pk, mode=PUBLIC)
    # Another payment of the same payee is entered and remembered so payee teaches again.
    services.take_mails(
        [
            _raw(
                "refother",
                mb_transfer_mail(
                    occurred="25-12-2026 16:05:00",
                    reference="FT_OTHER_OK",
                    payee="NGUYEN VAN A - 0000111122",
                ),
                sent_at=t2 + timedelta(minutes=5),
            )
        ],
        mailbox=MAILBOX,
        now=t2 + timedelta(minutes=5),
    )
    services.enter_mail(
        BankMail.objects.get(message_id="refother").pk,
        mode=PUBLIC,
        now=t2 + timedelta(minutes=5),
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    res_earlier_ref = services.take_mails(
        [
            _raw(
                "refearlier",
                mb_transfer_mail(
                    occurred="25-12-2026 16:00:00",
                    reference="FT_LATER_DEL",
                    payee="NGUYEN VAN A - 0000111122",
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t2 + timedelta(minutes=10),
    )
    assert res_earlier_ref == services.TakenMails(entered=0, waiting=1)
    row_earlier_ref = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "refearlier"
    )
    assert row_earlier_ref.reason is None

    # Card case (later notice skipped, another payment entered, earlier-sent notice arrives):
    services.take_mails(
        [
            _raw(
                "cardlater",
                mb_card_mail(
                    occurred="2026-12-25 16:10:00",
                    amount="-75,000 VND",
                    payee="TIEM CA PHE",
                ),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    card_later_entry = LedgerEntry.objects.get(mail__message_id="cardlater")
    services.delete_ledger_entry(card_later_entry.pk, mode=PUBLIC)
    services.take_mails(
        [
            _raw(
                "cardother",
                mb_card_mail(
                    occurred="2026-12-25 16:15:00",
                    amount="-80,000 VND",
                    payee="TIEM CA PHE",
                ),
                sent_at=t2 + timedelta(minutes=5),
            )
        ],
        mailbox=MAILBOX,
        now=t2 + timedelta(minutes=5),
    )
    services.enter_mail(
        BankMail.objects.get(message_id="cardother").pk,
        mode=PUBLIC,
        now=t2 + timedelta(minutes=5),
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    res_earlier_card = services.take_mails(
        [
            _raw(
                "cardearlier",
                mb_card_mail(
                    occurred="2026-12-25 16:10:00",
                    amount="-75,000 VND",
                    payee="TIEM CA PHE",
                ),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t2 + timedelta(minutes=10),
    )
    assert res_earlier_card == services.TakenMails(entered=0, waiting=1)
    row_earlier_card = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "cardearlier"
    )
    assert row_earlier_card.reason is None

    # Skipping a LATER duplicate must not mark the EARLIER waiting mail as announced before
    # and must not change the earlier waiting mail's state token.
    services.take_mails(
        [
            _raw(
                "wait1",
                mb_transfer_mail(
                    occurred="25-12-2026 16:30:00",
                    reference="FT_WAIT_DUP",
                    payee="NGUOI CHO - 0000444455",
                ),
                sent_at=t1,
            ),
            _raw(
                "wait2",
                mb_transfer_mail(
                    occurred="25-12-2026 16:30:00",
                    reference="FT_WAIT_DUP",
                    payee="NGUOI CHO - 0000444455",
                ),
                sent_at=t2,
            ),
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    wait1 = BankMail.objects.get(message_id="wait1")
    wait2 = BankMail.objects.get(message_id="wait2")
    assert mails.announced_before(wait1, mode=PUBLIC) is None
    assert mails.announced_before(wait2, mode=PUBLIC) == wait1
    token_before_skip = mails.waiting_row_state(wait1.pk, mode=PUBLIC)
    services.skip_mail(wait2.pk, mode=PUBLIC)
    assert mails.announced_before(wait1, mode=PUBLIC) is None
    assert mails.waiting_row_state(wait1.pk, mode=PUBLIC) == token_before_skip

    # Card case with equivalent decimal spellings: -12.3 USD and -12.30 USD match!
    services.take_mails(
        [
            _raw(
                "usdspell1",
                mb_card_mail(
                    occurred="2026-12-25 17:00:00",
                    amount="-12.3 USD",
                    payee="FOREIGN SHOP",
                ),
                sent_at=t1,
            ),
            _raw(
                "usdspell2",
                mb_card_mail(
                    occurred="2026-12-25 17:00:00",
                    amount="-12.30 USD",
                    payee="FOREIGN SHOP",
                ),
                sent_at=t2,
            ),
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    row_usd2 = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "usdspell2"
    )
    assert row_usd2.reason is WaitingReason.ANNOUNCED_BEFORE
    assert momo.pk is not None


def test_another_account_same_name_and_gone_wallet_wait_and_momo_chuyen_tien_waits() -> None:
    bank, momo, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)

    # Transfer to account 111122 remembered -> transfer to same name with account 333344 waits.
    services.take_mails(
        [
            _raw(
                "acc1",
                mb_transfer_mail(reference="FT1", payee="NGUYEN VAN TEST - 0000111122 (VCB)"),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="acc1").pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    assert services.take_mails(
        [
            _raw(
                "acc2",
                mb_transfer_mail(reference="FT2", payee="NGUYEN VAN TEST - 0000333344 (VCB)"),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    ) == services.TakenMails(entered=0, waiting=1)

    # Remembered transfer to `momo`, then `momo` closed -> next mail waits.
    services.take_mails(
        [
            _raw(
                "top1", mb_transfer_mail(reference="FT3", payee="NAP MOMO - 0000999999"), sent_at=t1
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="top1").pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.TRANSFER, "to_wallet": momo.pk},
        remember=True,
        expected_state=None,
    )
    services.update_wallet(momo.pk, mode=PUBLIC, now=t2, changes={"closed": True})
    assert services.take_mails(
        [
            _raw(
                "top2", mb_transfer_mail(reference="FT4", payee="NAP MOMO - 0000999999"), sent_at=t2
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    ) == services.TakenMails(entered=0, waiting=1)
    # Reopen momo for MoMo transfer test.
    services.update_wallet(momo.pk, mode=PUBLIC, now=t2, changes={"closed": False})

    # Remembered transfer whose receiving wallet was trashed (sync) -> waits.
    trashed_target = make_wallet("Ví rác", opened_on=START)
    services.take_mails(
        [
            _raw(
                "trt1", mb_card_mail(occurred="2026-12-25 08:00:00", payee="SHOP TRASH"), sent_at=t1
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    m_tr = BankMail.objects.get(message_id="trt1")
    vault.trash_entry(trashed_target.pk, mode=PRIVATE, now=t1)
    receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=bank,
        to_wallet=trashed_target,
        amount=45000,
        to_amount=45000,
        occurred_on=date(2026, 12, 25),
    )
    LedgerEntry.objects.filter(to_wallet=trashed_target).update(
        mail=m_tr, remember=True, source=LedgerSource.MAIL
    )
    BankMail.objects.filter(pk=m_tr.pk).update(state=MailState.SETTLED)
    assert services.take_mails(
        [
            _raw(
                "trt2", mb_card_mail(occurred="2026-12-25 09:00:00", payee="SHOP TRASH"), sent_at=t2
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    ) == services.TakenMails(entered=0, waiting=1)

    # MoMo "Chuyển tiền": waits every time, tick starts False, remember forced False.
    services.take_mails(
        [
            _raw(
                "momoct1",
                momo_mail(reference="CT1", payee="Chuyển tiền đến bạn"),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    row_ct1 = next(
        r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "momoct1"
    )
    assert row_ct1.remember is False
    e_ct1 = services.enter_mail(
        row_ct1.mail.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=row_ct1.state,
    )
    assert e_ct1.remember is False
    assert services.take_mails(
        [
            _raw(
                "momoct2",
                momo_mail(reference="CT2", payee="Chuyển tiền đến bạn"),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    ) == services.TakenMails(entered=0, waiting=1)


def test_three_waiting_mails_of_one_new_shop_entered_with_tokens_of_one_page() -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    base = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)
    services.take_mails(
        [
            _raw(
                f"shop{i}",
                mb_card_mail(occurred=f"2026-12-25 08:0{i}:00", payee="QUAN MOI"),
                sent_at=base + timedelta(minutes=i),
            )
            for i in range(3)
        ],
        mailbox=MAILBOX,
        now=base + timedelta(minutes=5),
    )
    page = mails.waiting_rows(mode=PUBLIC)
    assert len(page.rows) == 3

    for row in page.rows:
        services.enter_mail(
            row.mail.pk,
            mode=PUBLIC,
            now=base + timedelta(minutes=5),
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
            remember=True,
            expected_state=row.state,
        )

    assert mails.count_waiting_mails(mode=PUBLIC) == 0
    assert LedgerEntry.objects.filter(source=LedgerSource.MAIL).count() == 3


# --- 2. Foreign estimate --------------------------------------------------------------


def test_foreign_estimate_rounding_newest_wins_and_non_teaching_ignored() -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    income_cat = make_category("Hoàn", flow=CategoryFlow.INCOME)
    t1 = datetime(2026, 12, 20, 1, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 22, 1, 0, tzinfo=UTC)
    t3 = datetime(2026, 12, 24, 1, 0, tzinfo=UTC)
    t4 = datetime(2026, 12, 25, 1, 0, tzinfo=UTC)

    def _row_amount(message_id: str) -> int | None:
        return next(
            r.amount
            for r in mails.waiting_rows(mode=PUBLIC).rows
            if r.mail.message_id == message_id
        )

    # No previous payment -> None.
    services.take_mails(
        [
            _raw(
                "f0",
                mb_card_mail(occurred="2026-12-20 08:00:00", amount="-12.34 USD", payee="ACME"),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    m0 = BankMail.objects.get(message_id="f0")
    assert _row_amount("f0") is None

    # 10 USD = 255 000 -> 12.34 USD estimates 314 670.
    services.take_mails(
        [
            _raw(
                "f1",
                mb_card_mail(occurred="2026-12-21 08:00:00", amount="-10.00 USD", payee="ACME"),
                sent_at=t1 + timedelta(hours=1),
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="f1").pk,
        mode=PUBLIC,
        now=t2,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk, "amount": "255000"},
        remember=True,
        expected_state=None,
    )
    row_m0 = next(r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.pk == m0.pk)
    assert row_m0.amount == 314_670
    assert displays.waiting_reason_text(row_m0) == (
        "Ước tính từ lần trước: sửa theo số ngân hàng đã trừ."
    )

    # Second payment 6 USD = 150 005 is newer -> 3 USD gives 75 003 (half up, not 75 002!).
    services.take_mails(
        [
            _raw(
                "f2",
                mb_card_mail(occurred="2026-12-22 08:00:00", amount="-6.00 USD", payee="ACME"),
                sent_at=t2,
            ),
            _raw(
                "f3",
                mb_card_mail(occurred="2026-12-24 08:00:00", amount="-3.00 USD", payee="ACME"),
                sent_at=t3,
            ),
        ],
        mailbox=MAILBOX,
        now=t3,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="f2").pk,
        mode=PUBLIC,
        now=t3,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk, "amount": "150005"},
        remember=False,
        expected_state=None,
    )
    assert _row_amount("f3") == 75_003

    # A payment that failed check or is a Thu now does NOT count for estimate.
    services.take_mails(
        [
            _raw(
                "badest",
                mb_card_mail(
                    occurred="2026-12-24 09:00:00",
                    amount="-10.00 USD",
                    payee="ONLY_BAD",
                    auth_results=None,
                ),
                sent_at=t3,
            ),
            _raw(
                "thuest",
                mb_card_mail(occurred="2026-12-24 09:00:00", amount="-10.00 USD", payee="ONLY_THU"),
                sent_at=t3,
            ),
        ],
        mailbox=MAILBOX,
        now=t3,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="badest").pk,
        mode=PUBLIC,
        now=t3,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk, "amount": "250000"},
        remember=False,
        expected_state=None,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="thuest").pk,
        mode=PUBLIC,
        now=t3,
        values={"flow": LedgerFlow.INCOME, "category": income_cat.pk, "amount": "250000"},
        remember=False,
        expected_state=None,
    )
    services.take_mails(
        [
            _raw(
                "badnext",
                mb_card_mail(occurred="2026-12-25 08:00:00", amount="-5.00 USD", payee="ONLY_BAD"),
                sent_at=t4,
            ),
            _raw(
                "thunext",
                mb_card_mail(occurred="2026-12-25 08:00:00", amount="-5.00 USD", payee="ONLY_THU"),
                sent_at=t4,
            ),
        ],
        mailbox=MAILBOX,
        now=t4,
    )
    assert _row_amount("badnext") is None
    assert _row_amount("thunext") is None


# --- 3. Skip, bring back, enter again, stale token & wallet checks --------------------


def test_skip_reopen_enter_again_and_deleted_entry_and_stale_tokens() -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    services.take_mails(
        [_raw("cycle1", mb_card_mail(occurred="2026-12-25 09:00:00", payee="QUAN A"), sent_at=t1)],
        mailbox=MAILBOX,
        now=t1,
    )
    [row] = mails.waiting_rows(mode=PUBLIC).rows
    mail_pk = row.mail.pk
    stale_token = row.state
    revs = [row.mail.rev]

    # Skip -> settled; skipping twice writes nothing.
    skipped = services.skip_mail(mail_pk, mode=PUBLIC, expected_state=stale_token)
    assert skipped.state == MailState.SETTLED
    revs.append(skipped.rev)
    before = SyncChange.objects.count()
    with pytest.raises(services.MailChangedMeanwhile):
        services.skip_mail(mail_pk, mode=PUBLIC, expected_state=stale_token)
    with pytest.raises(services.MailChangedMeanwhile):
        services.enter_mail(
            mail_pk,
            mode=PUBLIC,
            now=t1,
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
            remember=True,
            expected_state=stale_token,
        )
    assert SyncChange.objects.count() == before

    # Bring back -> waiting, round=1; reopening twice writes nothing.
    reopened = services.reopen_mail(
        mail_pk, mode=PUBLIC, expected_state=mails.settled_mail_state(skipped)
    )
    assert (reopened.state, reopened.round) == (MailState.WAITING, 1)
    revs.append(reopened.rev)
    before = SyncChange.objects.count()
    with pytest.raises(services.MailChangedMeanwhile):
        services.reopen_mail(mail_pk, mode=PUBLIC)
    assert SyncChange.objects.count() == before

    # Stale token from round 0 is refused with nothing written.
    before = SyncChange.objects.count()
    with pytest.raises(services.MailChangedMeanwhile):
        services.enter_mail(
            mail_pk,
            mode=PUBLIC,
            now=t1,
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
            remember=True,
            expected_state=stale_token,
        )
    assert SyncChange.objects.count() == before

    # Enter in round 1.
    [row_r1] = mails.waiting_rows(mode=PUBLIC).rows
    e_r1 = services.enter_mail(
        mail_pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=row_r1.state,
    )
    m_after_r1 = BankMail.objects.get(pk=mail_pk)
    revs.append(m_after_r1.rev)

    # Reopening while transaction exists is refused!
    before = SyncChange.objects.count()
    with pytest.raises(services.MailChangedMeanwhile):
        services.reopen_mail(mail_pk, mode=PUBLIC)
    assert SyncChange.objects.count() == before

    # Delete transaction: mail counts as skipped -> reopen gives round 2 and a new id.
    services.delete_ledger_entry(e_r1.pk, mode=PUBLIC)
    assert mails.count_waiting_mails(mode=PUBLIC) == 0
    reopened2 = services.reopen_mail(mail_pk, mode=PUBLIC)
    assert (reopened2.state, reopened2.round) == (MailState.WAITING, 2)
    revs.append(reopened2.rev)

    e_r2 = services.enter_mail(
        mail_pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    revs.append(BankMail.objects.get(pk=mail_pk).rev)
    assert e_r2.pk != e_r1.pk
    assert len(revs) == len(set(revs))  # no version used twice!


def test_wallet_check_at_12_matches_when_mail_paid_at_11_arrives_at_14_after_payment_at_13() -> (
    None
):
    bank, _, _, coffee, _ = _setup_wallets_and_cats()
    t11 = datetime(2026, 12, 25, 11, 0, 0, tzinfo=VN)
    t12 = datetime(2026, 12, 25, 12, 0, 0, tzinfo=VN)
    t13 = datetime(2026, 12, 25, 13, 0, 0, tzinfo=VN)
    t14 = datetime(2026, 12, 25, 14, 0, 0, tzinfo=VN)

    # Wallet starts at 10 000 000. At 12:00 check balance after 11:00 payment (45 000): 9 955 000.
    check = services.create_wallet_check(
        bank.pk, mode=PUBLIC, now=t12, balance="9955000", checked_on=date(2026, 12, 25)
    )
    # Force check's UUIDv7 timestamp to t12 so the test does not depend on wall-clock time.
    check_id_at_12 = derived_id(t12, "check-at-12")
    type(check).objects.filter(pk=check.pk).update(id=check_id_at_12)

    # Another payment at 13:00 (100 000) entered at 13:00.
    later_entry = services.create_ledger_entry(
        mode=PUBLIC,
        now=t13,
        flow=LedgerFlow.EXPENSE,
        wallet_id=bank.pk,
        category_id=coffee.pk,
        amount="100000",
        occurred_on=date(2026, 12, 25),
        note="Khoản lúc 13 giờ",
    )
    later_id_at_13 = derived_id(t13, "entry-at-13")
    LedgerEntry.objects.filter(pk=later_entry.pk).update(id=later_id_at_13)

    # Mail of the 11:00 payment arrives at 14:00 and is entered at 14:00.
    services.take_mails(
        [
            _raw(
                "latemail",
                mb_card_mail(
                    occurred="2026-12-25 11:00:00", amount="-45,000 VND", payee="CA PHE 11H"
                ),
                sent_at=t14.astimezone(UTC),
            )
        ],
        mailbox=MAILBOX,
        now=t14.astimezone(UTC),
    )
    mail_entry = services.enter_mail(
        BankMail.objects.get(message_id="latemail").pk,
        mode=PUBLIC,
        now=t14.astimezone(UTC),
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    assert made_at(mail_entry.pk) == t11.astimezone(UTC)

    [result] = checks.wallet_checks(bank.pk, mode=PUBLIC)
    assert result.state is checks.CheckState.MATCHED
    assert result.ledger_balance == 9_955_000


# --- 5. take_mails batch behaviour and logs -------------------------------------------


def test_take_mails_idempotent_handles_bad_and_other_and_logs_counts_only(
    caplog: pytest.LogCaptureFixture,
) -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    secret_payee = "SECRET_SHOP_999"
    secret_subject = "SECRET_PROMO_888"

    # Seed secret_payee so second mail auto-enters.
    services.take_mails(
        [
            _raw(
                "seedlog",
                mb_card_mail(occurred="2026-12-24 08:00:00", payee=secret_payee),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="seedlog").pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    batch = [
        _raw("good1", mb_card_mail(occurred="2026-12-25 08:00:00", payee=secret_payee), sent_at=t1),
        _raw("bad1", mb_card_mail(amount="-0 VND"), sent_at=t1),
        _raw("promo1", advertising_mail(subject=secret_subject), sent_at=t1),
        _raw("good2", mb_card_mail(occurred="2026-12-25 09:00:00", payee="NEW SHOP"), sent_at=t1),
    ]
    with caplog.at_level(logging.INFO, logger="apps.finance.services.mails"):
        first = services.take_mails(batch, mailbox=MAILBOX, now=t1)
    assert first == services.TakenMails(entered=1, waiting=2)
    assert BankMail.objects.get(message_id="promo1").state == MailState.OTHER
    assert BankMail.objects.get(message_id="promo1").subject == secret_subject

    # Logs carry counts only, never payee, subject, message_id or mailbox.
    assert caplog.text
    for secret in (secret_payee, secret_subject, "good1", "promo1", MAILBOX):
        assert secret not in caplog.text

    # Running the same list twice writes nothing.
    before = SyncChange.objects.count()
    second = services.take_mails(batch, mailbox=MAILBOX, now=t1)
    assert second == services.TakenMails(entered=0, waiting=0)
    assert SyncChange.objects.count() == before


def test_take_mails_failure_at_second_leaves_first_committed() -> None:
    _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    with pytest.raises(services.InvalidMailValue):
        services.take_mails(
            [
                _raw("firstok", mb_card_mail(payee="FIRST SHOP"), sent_at=t1),
                _raw("bad id with spaces!", mb_card_mail(payee="SECOND SHOP"), sent_at=t1),
            ],
            mailbox=MAILBOX,
            now=t1,
        )
    assert BankMail.objects.filter(message_id="firstok").exists()
    assert BankMail.objects.count() == 1


def test_conflict_arriving_mid_take_mails_stops_second_mail_from_auto_entering(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from apps.finance import bank_mails

    _, _, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    services.take_mails(
        [
            _raw(
                "midseed", mb_card_mail(occurred="2026-12-24 08:00:00", payee="MIDSHOP"), sent_at=t1
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="midseed").pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )

    real_read = bank_mails.read_mail
    calls = 0

    def _read_with_mid_conflict(raw: bytes, *, minor_units: dict[str, int]) -> bank_mails.ReadMail:
        nonlocal calls
        calls += 1
        if calls == 2:
            # A sync arrived between mail 1 and mail 2 and held a conflict on mid1's transaction.
            newest_entry = LedgerEntry.objects.get(mail__message_id="mid1")
            Conflict.objects.create(
                entity="finance.ledgerentry",
                entity_id=newest_entry.pk,
                kind=ConflictKind.BOTH_EDITED,
                machine="laptop",
                sequence=1,
                incoming='{"record": null}',
                detected_at=t1,
            )
        return real_read(raw, minor_units=minor_units)

    monkeypatch.setattr(bank_mails, "read_mail", _read_with_mid_conflict)
    result = services.take_mails(
        [
            _raw("mid1", mb_card_mail(occurred="2026-12-25 08:00:00", payee="MIDSHOP"), sent_at=t1),
            _raw(
                "mid2",
                mb_card_mail(occurred="2026-12-25 09:00:00", payee="MIDSHOP"),
                sent_at=t1 + timedelta(minutes=5),
            ),
        ],
        mailbox=MAILBOX,
        now=t1 + timedelta(minutes=5),
    )
    assert result == services.TakenMails(entered=1, waiting=1)
    assert LedgerEntry.objects.filter(mail__message_id="mid1").exists()
    assert not LedgerEntry.objects.filter(mail__message_id="mid2").exists()


# --- Review round 1 regressions -------------------------------------------------------


def test_open_conflict_naming_unknown_wallet_stops_teaching_in_public_and_repr_hides_data() -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)
    services.take_mails(
        [_raw("unkconf1", mb_card_mail(payee="SECRET SHOP CONFLICT"), sent_at=t1)],
        mailbox=MAILBOX,
        now=t1,
    )
    m1 = BankMail.objects.get(message_id="unkconf1")
    e1 = services.enter_mail(
        m1.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    # Incoming conflict on e1 names a wallet UUID unknown to this machine (hidden from PUBLIC).
    unknown_wallet_id = str(derived_id(t1, "unknown-wallet"))
    Conflict.objects.create(
        entity="finance.ledgerentry",
        entity_id=e1.pk,
        kind=ConflictKind.BOTH_EDITED,
        machine="laptop",
        sequence=1,
        incoming=json.dumps(
            {
                "entity": "finance.ledgerentry",
                "id": str(e1.pk),
                "rev": str(derived_id(t1, "other-rev")),
                "record": {
                    "row": {
                        "wallet_id": unknown_wallet_id,
                    }
                },
            }
        ),
        detected_at=t1,
    )
    services.take_mails(
        [_raw("unkconf2", mb_card_mail(payee="SECRET SHOP CONFLICT"), sent_at=t2)],
        mailbox=MAILBOX,
        now=t2,
    )
    m2 = BankMail.objects.get(message_id="unkconf2")
    assert mails.last_choice(m2, mode=PUBLIC) is None
    assert not LedgerEntry.objects.filter(mail=m2).exists()
    [row] = mails.waiting_rows(mode=PUBLIC).rows
    assert row.mail.pk == m2.pk
    row_repr = repr(row)
    assert "SECRET SHOP CONFLICT" not in row_repr
    assert "45000" not in row_repr


def test_take_mails_year_one_mail_waits_and_following_good_mail_succeeds() -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    services.take_mails(
        [
            _raw(
                "y1seed",
                mb_card_mail(occurred="2026-12-24 08:00:00", payee="GOOD SHOP"),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="y1seed").pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    res = services.take_mails(
        [
            _raw(
                "yearone",
                mb_card_mail(occurred="0001-01-01 00:00:00", payee="BAD YEAR"),
                sent_at=t1,
            ),
            _raw(
                "aftery1",
                mb_card_mail(occurred="2026-12-25 09:00:00", payee="GOOD SHOP"),
                sent_at=t1,
            ),
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    assert res == services.TakenMails(entered=1, waiting=1)
    assert BankMail.objects.get(message_id="yearone").occurred_at is None
    assert LedgerEntry.objects.filter(mail__message_id="aftery1").exists()


def test_unticked_transfer_to_closed_wallet_keeps_no_target_and_no_tick() -> None:
    _, momo, _, _, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)
    services.take_mails(
        [
            _raw(
                "untick1",
                mb_card_mail(occurred="2026-12-25 08:00:00", payee="SHOP UNTICK"),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="untick1").pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.TRANSFER, "to_wallet": momo.pk},
        remember=False,
        expected_state=None,
    )
    services.update_wallet(momo.pk, mode=PUBLIC, now=t2, changes={"closed": True})
    services.take_mails(
        [
            _raw(
                "untick2",
                mb_card_mail(occurred="2026-12-25 09:00:00", payee="SHOP UNTICK"),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    [row] = mails.waiting_rows(mode=PUBLIC).rows
    assert row.mail.message_id == "untick2"
    assert row.target is None
    assert row.remember is False


def test_entry_that_lost_its_mail_with_remember_on_can_be_edited_and_clears_remember() -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    services.take_mails(
        [_raw("lostm", mb_card_mail(payee="SHOP LOST"), sent_at=t1)],
        mailbox=MAILBOX,
        now=t1,
    )
    mail = BankMail.objects.get(message_id="lostm")
    entry = services.enter_mail(
        mail.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    assert entry.remember is True
    # Simulate SET_NULL removing the mail reference while remember stayed True.
    LedgerEntry.objects.filter(pk=entry.pk).update(mail=None)

    edited = services.update_ledger_entry(
        entry.pk, mode=PUBLIC, now=t1, changes={"note": "Sửa sau khi mất thư"}
    )
    assert edited.note == "Sửa sau khi mất thư"
    assert edited.remember is False
    # Sending remember explicitly on an entry without a mail is still refused.
    with pytest.raises(services.InvalidLedgerValue):
        services.update_ledger_entry(entry.pk, mode=PUBLIC, now=t1, changes={"remember": True})


def test_waiting_rows_queries_do_not_grow_with_rows_beyond_announced_before() -> None:
    _, _, _, coffee, _ = _setup_wallets_and_cats()
    base = datetime(2026, 12, 20, 1, 0, tzinfo=UTC)
    # Seed 30 settled foreign USD payments (so both last_choice and estimated_amount run!).
    for i in range(30):
        at = base + timedelta(minutes=i)
        mid = f"seedq{i:02d}"
        services.take_mails(
            [
                _raw(
                    mid,
                    mb_card_mail(
                        occurred=f"2026-12-20 08:{i:02d}:00",
                        amount="-10.00 USD",
                        payee=f"SHOP QUERY {i:02d}",
                    ),
                    sent_at=at,
                )
            ],
            mailbox=MAILBOX,
            now=at,
        )
        services.enter_mail(
            BankMail.objects.get(message_id=mid).pk,
            mode=PUBLIC,
            now=at,
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk, "amount": "255000"},
            remember=True,
            expected_state=None,
        )

    def _add_waiting(start: int, end: int) -> None:
        raws = [
            _raw(
                f"waitq{i:02d}",
                mb_card_mail(
                    occurred=f"2026-12-25 08:{i:02d}:00",
                    amount="-12.34 USD",
                    payee=f"SHOP QUERY {i:02d}",
                ),
                sent_at=AT_DEC_25 + timedelta(minutes=i),
            )
            for i in range(start, end)
        ]
        services.take_mails(raws, mailbox=MAILBOX, now=AT_DEC_25 + timedelta(hours=1))

    _add_waiting(0, 3)
    with CaptureQueriesContext(connection) as q3:
        page3 = mails.waiting_rows(mode=PUBLIC)
    assert len(page3.rows) == 3
    assert all(r.amount == 314_670 for r in page3.rows)

    _add_waiting(3, 30)
    with CaptureQueriesContext(connection) as q30:
        page30 = mails.waiting_rows(mode=PUBLIC)
    assert len(page30.rows) == 30
    assert all(r.amount == 314_670 for r in page30.rows)

    # Foreign card rows run at most 1 indexed announced_before query per row; everything else is
    # fixed per page (no per-row last_choice, estimated_amount or conflict queries).
    assert len(q30) - len(q3) == 27

    # waiting_row_state must not touch conflicts or categories.
    first_pk = page30.rows[0].mail.pk
    with CaptureQueriesContext(connection) as qstate:
        token = mails.waiting_row_state(first_pk, mode=PUBLIC)
    assert token == page30.rows[0].state
    sql_joined = "\n".join(item["sql"] for item in qstate)
    assert "sync_conflict" not in sql_joined
    assert "finance_category" not in sql_joined


def test_remaining_rules_tokens_defaults_entry_id_momo_auto_and_estimate_exclusions() -> None:
    bank, momo, _, coffee, _ = _setup_wallets_and_cats()
    eur = make_wallet(
        "Ví EUR",
        wallet_type=WalletType.SAVINGS,
        currency_id=currency_id("EUR"),
        opened_on=START,
        opening_balance="1000.00",
    )
    t1 = datetime(2026, 12, 25, 2, 0, tzinfo=UTC)
    t2 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)

    # 1. Default ticks: new MB transfer -> False, new card -> True, new MoMo shop -> True.
    services.take_mails(
        [
            _raw(
                "deftr",
                mb_transfer_mail(reference="FTDEF", payee="NGUOI MOI - 0000123456"),
                sent_at=t1,
            ),
            _raw("defcard", mb_card_mail(payee="SHOP CARD MOI"), sent_at=t1 + timedelta(seconds=1)),
            _raw(
                "defmomo",
                momo_mail(
                    occurred="2026-12-25 10:00:00",
                    amount="65.000",
                    payee="Tiệm MoMo",
                    reference="MOMODEF1",
                    paid_from="Ví MoMo",
                ),
                sent_at=t1 + timedelta(seconds=2),
            ),
        ],
        mailbox=MAILBOX,
        now=t1,
    )
    rows_by_id = {r.mail.message_id: r for r in mails.waiting_rows(mode=PUBLIC).rows}
    assert rows_by_id["deftr"].remember is False
    assert rows_by_id["defcard"].remember is True
    assert rows_by_id["defmomo"].remember is True

    # 2. Remembered MoMo shop paid from "Ví MoMo" enters automatically on the next mail.
    services.enter_mail(
        rows_by_id["defmomo"].mail.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=rows_by_id["defmomo"].state,
    )
    assert services.take_mails(
        [
            _raw(
                "defmomo2",
                momo_mail(
                    occurred="2026-12-25 11:00:00",
                    amount="70.000",
                    payee="Tiệm MoMo",
                    reference="MOMODEF2",
                    paid_from="Ví MoMo",
                ),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    ) == services.TakenMails(entered=1, waiting=0)
    e_momo = LedgerEntry.objects.get(mail__message_id="defmomo2")
    assert (e_momo.wallet_id, e_momo.amount, e_momo.category_id) == (momo.pk, 70000, coffee.pk)

    # 3. Stale token after tail moved to another wallet raises MailChangedMeanwhile (no writes).
    other_bank = make_wallet("Ngân hàng 2", opened_on=START, opening_balance="1000000")
    card_row = rows_by_id["defcard"]
    services.update_wallet(bank.pk, mode=PUBLIC, now=t2, changes={"mail_tails": "6789"})
    services.update_wallet(other_bank.pk, mode=PUBLIC, now=t2, changes={"mail_tails": "4321"})
    before = SyncChange.objects.count()
    with pytest.raises(services.MailChangedMeanwhile):
        services.enter_mail(
            card_row.mail.pk,
            mode=PUBLIC,
            now=t2,
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
            remember=True,
            expected_state=card_row.state,
        )
    assert SyncChange.objects.count() == before
    # Move tail 4321 back to bank.
    services.update_wallet(other_bank.pk, mode=PUBLIC, now=t2, changes={"mail_tails": ""})
    services.update_wallet(bank.pk, mode=PUBLIC, now=t2, changes={"mail_tails": "6789, 4321"})

    # 4. Stale token after a matching MoMo "paid from elsewhere" payment was entered.
    tr_row = next(r for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "deftr")
    services.take_mails(
        [
            _raw(
                "momomatch",
                momo_mail(
                    occurred="2026-12-25 14:20:00",
                    amount="150.000",
                    payee="Cửa hàng khớp",
                    reference="MOMOMATCH1",
                    paid_from="MB Bank",
                ),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    services.enter_mail(
        BankMail.objects.get(message_id="momomatch").pk,
        mode=PUBLIC,
        now=t2,
        values={"flow": LedgerFlow.EXPENSE, "wallet": bank.pk, "category": coffee.pk},
        remember=False,
        expected_state=None,
    )
    before = SyncChange.objects.count()
    with pytest.raises(services.MailChangedMeanwhile):
        services.enter_mail(
            tr_row.mail.pk,
            mode=PUBLIC,
            now=t2,
            values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
            remember=False,
            expected_state=tr_row.state,
        )
    assert SyncChange.objects.count() == before

    # 5. entry_id takes sent_at when sent_at < occurred_at, and when not read (occurred_at is None).
    sent_earlier = datetime(2026, 12, 25, 1, 0, 0, tzinfo=UTC)  # 08:00 VN
    services.take_mails(
        [
            _raw(
                "sentearly",
                mb_card_mail(occurred="2026-12-25 09:00:00", payee="EARLY SEND"),
                sent_at=sent_earlier,
            ),
            _raw("notreadid", mb_card_mail(amount="-0 VND"), sent_at=sent_earlier),
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    m_early = BankMail.objects.get(message_id="sentearly")
    m_notread = BankMail.objects.get(message_id="notreadid")
    assert made_at(mails.entry_id(m_early)) == sent_earlier
    assert made_at(mails.entry_id(m_notread)) == sent_earlier

    # 6. Estimate leaves out a mail in conflict and one paid from a wallet of another currency.
    services.take_mails(
        [
            _raw(
                "esteur",
                mb_card_mail(occurred="2026-12-24 08:00:00", amount="-10.00 USD", payee="FX SHOP"),
                sent_at=t1 - timedelta(days=1),
            ),
            _raw(
                "estconf",
                mb_card_mail(occurred="2026-12-24 09:00:00", amount="-10.00 USD", payee="FX SHOP"),
                sent_at=t1 - timedelta(hours=20),
            ),
            _raw(
                "estnext",
                mb_card_mail(occurred="2026-12-25 12:00:00", amount="-10.00 USD", payee="FX SHOP"),
                sent_at=t2,
            ),
        ],
        mailbox=MAILBOX,
        now=t2,
    )
    m_eur = BankMail.objects.get(message_id="esteur")
    services.enter_mail(
        m_eur.pk,
        mode=PUBLIC,
        now=t2,
        values={
            "flow": LedgerFlow.EXPENSE,
            "wallet": eur.pk,
            "category": coffee.pk,
            "amount": "9.50",
        },
        remember=True,
        expected_state=None,
    )
    m_conf = BankMail.objects.get(message_id="estconf")
    e_conf = services.enter_mail(
        m_conf.pk,
        mode=PUBLIC,
        now=t2,
        values={
            "flow": LedgerFlow.EXPENSE,
            "wallet": bank.pk,
            "category": coffee.pk,
            "amount": "260000",
        },
        remember=True,
        expected_state=None,
    )
    entry_conflict = Conflict.objects.create(
        entity="finance.ledgerentry",
        entity_id=e_conf.pk,
        kind=ConflictKind.BOTH_EDITED,
        machine="laptop",
        sequence=2,
        incoming='{"record": null}',
        detected_at=t2,
    )

    def _est_next_amount() -> int | None:
        return next(
            r.amount for r in mails.waiting_rows(mode=PUBLIC).rows if r.mail.message_id == "estnext"
        )

    assert _est_next_amount() is None

    # A conflict on the BankMail itself also excludes it from the estimate.
    entry_conflict.delete()
    assert _est_next_amount() == 260000
    Conflict.objects.create(
        entity="finance.bankmail",
        entity_id=m_conf.pk,
        kind=ConflictKind.BOTH_EDITED,
        machine="laptop",
        sequence=3,
        incoming='{"record": null}',
        detected_at=t2,
    )
    assert _est_next_amount() is None


def test_mb_bill_waits_with_note_and_learns_per_customer_code() -> None:
    bank, _, _, coffee, _ = _setup_wallets_and_cats()
    t1 = datetime(2026, 12, 22, 2, 15, tzinfo=UTC)
    t2 = datetime(2026, 12, 23, 2, 15, tzinfo=UTC)
    t3 = datetime(2026, 12, 24, 2, 15, tzinfo=UTC)

    # First bill waits with its note and unticked "Lần sau tự ghi".
    assert services.take_mails(
        [
            _raw(
                "bill1",
                mb_bill_mail(reference="26356000000000001", customer_code="0000111122"),
                sent_at=t1,
            )
        ],
        mailbox=MAILBOX,
        now=t1,
    ) == services.TakenMails(entered=0, waiting=1)

    waiting = mails.waiting_rows(mode=PUBLIC)
    assert len(waiting.rows) == 1
    row1 = waiting.rows[0]
    assert row1.payee_display == "Thanh toán hóa đơn"
    assert row1.note == "Thanh toán hóa đơn · Mã khách hàng 0000111122"
    assert row1.remember is False
    assert row1.reason is None
    assert row1.wallet == bank
    assert row1.amount == 150000

    entered1 = services.enter_mail(
        row1.mail.pk,
        mode=PUBLIC,
        now=t1,
        values={"flow": LedgerFlow.EXPENSE, "category": coffee.pk},
        remember=True,
        expected_state=None,
    )
    assert entered1.note == "Thanh toán hóa đơn · Mã khách hàng 0000111122"
    assert entered1.remember is True
    assert entered1.source == LedgerSource.MAIL

    # Next bill of the same customer code enters automatically.
    assert services.take_mails(
        [
            _raw(
                "bill2",
                mb_bill_mail(
                    occurred="23-12-2026 09:15:00",
                    reference="26356000000000002",
                    customer_code="0000111122",
                    amount="(VND) 200,000.00",
                ),
                sent_at=t2,
            )
        ],
        mailbox=MAILBOX,
        now=t2,
    ) == services.TakenMails(entered=1, waiting=0)

    mail2 = BankMail.objects.get(message_id="bill2")
    entry2 = LedgerEntry.objects.get(mail=mail2)
    assert entry2.category_id == coffee.pk
    assert entry2.wallet_id == bank.pk
    assert entry2.amount == 200000
    assert entry2.note == "Thanh toán hóa đơn · Mã khách hàng 0000111122"
    assert entry2.remember is True
    assert entry2.source == LedgerSource.MAIL

    # A bill of another customer code still waits without inheriting the choice.
    assert services.take_mails(
        [
            _raw(
                "bill3",
                mb_bill_mail(
                    occurred="24-12-2026 09:15:00",
                    reference="26356000000000003",
                    customer_code="0000999988",
                    content="TIEN NUOC THANG 12",
                ),
                sent_at=t3,
            )
        ],
        mailbox=MAILBOX,
        now=t3,
    ) == services.TakenMails(entered=0, waiting=1)

    waiting_after = mails.waiting_rows(mode=PUBLIC)
    assert len(waiting_after.rows) == 1
    row3 = waiting_after.rows[0]
    assert row3.mail.message_id == "bill3"
    assert row3.payee_display == "Thanh toán hóa đơn"
    assert row3.note == "Thanh toán hóa đơn · Mã khách hàng 0000999988 · TIEN NUOC THANG 12"
    assert row3.target is None
    assert row3.reason is None
    assert row3.remember is False
