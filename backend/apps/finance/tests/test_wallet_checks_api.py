"""HTTP API for wallet checks (docs/modules/finance.md → Wallet checks)."""

from __future__ import annotations

from datetime import UTC, date, datetime

import pytest
from django.utils import timezone

from apps.finance import services
from apps.finance.models import CategoryFlow, WalletCheck
from apps.finance.tests.factories import (
    NOW,
    PRIVATE,
    book,
    currency_id,
    make_category,
    make_wallet,
    transfer,
    uuid7_at,
)
from apps.vault import services as vault
from shared.ids import new_id
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
FORMAT = "application/json"
START = date(2026, 1, 1)


def test_wallet_checks_api_crud_states_and_pin_invariance() -> None:
    client = make_owner_client()
    wallet = make_wallet(
        "Ví USD",
        currency_id=currency_id("USD"),
        opened_on=date(2026, 12, 1),
        opening_balance="100.00",
    )
    other_usd = make_wallet(
        "Ví USD 2",
        currency_id=currency_id("USD"),
        opened_on=date(2026, 12, 1),
        opening_balance="50.00",
    )
    expense = make_category("Ăn uống", flow=CategoryFlow.EXPENSE)
    income = make_category("Hoàn tiền", flow=CategoryFlow.INCOME)

    url = f"/api/wallets/{wallet.pk}/checks"
    assert client.get(url).status_code == 200
    assert client.get(url).json() == []

    # 1. Matching check on Dec 5 (POST -> 201 with detail shape).
    created_match = client.post(
        url, {"balance": "100.00", "checked_on": "2026-12-05"}, content_type=FORMAT
    )
    assert created_match.status_code == 201, created_match.content
    match_data = created_match.json()
    assert match_data == {
        "id": match_data["id"],
        "checked_on": "2026-12-05",
        "balance": "100.00",
        "state": "matched",
        "ledger_balance": "100.00",
        "difference": "0.00",
        "since": None,
        "entries": [],
        "entry_count": 0,
        "hints": [],
    }

    # 2. Entries in range [Dec 5, Dec 10] that trigger all three hint reasons for d = +20.00.
    e_extra = book(wallet, expense, "20.00", occurred_on=date(2026, 12, 6))
    e_wrong = book(wallet, expense, "10.00", occurred_on=date(2026, 12, 7))
    e_other = book(other_usd, income, "20.00", occurred_on=date(2026, 12, 8))
    # App balance on Dec 10: 100.00 - 20.00 - 10.00 = 70.00. Real = 90.00 -> d = +20.00.
    created_off = client.post(
        url, {"balance": "90.00", "checked_on": "2026-12-10"}, content_type=FORMAT
    )
    assert created_off.status_code == 201, created_off.content
    off_data = created_off.json()
    assert off_data["state"] == "off"
    assert (off_data["balance"], off_data["ledger_balance"], off_data["difference"]) == (
        "90.00",
        "70.00",
        "20.00",
    )
    assert off_data["since"] == {"id": match_data["id"], "checked_on": "2026-12-05"}
    assert [row["id"] for row in off_data["entries"]] == [str(e_wrong.pk), str(e_extra.pk)]
    assert off_data["entry_count"] == 2
    assert [(h["entry"]["id"], h["reason"]) for h in off_data["hints"]] == [
        (str(e_other.pk), "other_wallet"),
        (str(e_wrong.pk), "wrong_way"),
        (str(e_extra.pk), "extra"),
    ]
    # Entry payload matches /api/ledger shape.
    assert off_data["entries"][0] == client.get(f"/api/ledger/{e_wrong.pk}").json()

    # GET detail matches POST response; identical in PUBLIC and PRIVATE modes.
    public_detail = client.get(f"{url}/{off_data['id']}").json()
    assert public_detail == off_data
    public_list = client.get(url).json()
    assert public_list == [
        {
            "id": off_data["id"],
            "checked_on": "2026-12-10",
            "balance": "90.00",
            "state": "off",
            "ledger_balance": "70.00",
            "difference": "20.00",
        },
        {
            "id": match_data["id"],
            "checked_on": "2026-12-05",
            "balance": "100.00",
            "state": "matched",
            "ledger_balance": "100.00",
            "difference": "0.00",
        },
    ]

    # Unlock PIN -> exact same answers.
    unlock(client)
    assert client.get(url).json() == public_list
    assert client.get(f"{url}/{off_data['id']}").json() == public_detail

    # 3. Default checked_on is today, negative difference formats with minus.
    created_default = client.post(url, {"balance": "65.50"}, content_type=FORMAT)
    assert created_default.status_code == 201
    default_data = created_default.json()
    assert default_data["checked_on"] == timezone.localdate().isoformat()
    assert default_data["difference"] == "-4.50"

    # 4. Same-day matched check lists later entries of that day.
    same_day = date(2026, 12, 12)
    same_wallet = make_wallet("Ví cùng ngày", opened_on=START, opening_balance="500000")
    chk_same = WalletCheck.objects.create(
        id=uuid7_at(datetime(2026, 12, 12, 5, 0, tzinfo=UTC), 1),
        wallet=same_wallet,
        checked_on=same_day,
        balance=500_000,
    )
    later_xfer = transfer(
        same_wallet, make_wallet("Ví nhận", opened_on=START), "50000", occurred_on=same_day
    )
    same_resp = client.get(f"/api/wallets/{same_wallet.pk}/checks/{chk_same.pk}")
    assert same_resp.status_code == 200
    assert same_resp.json()["state"] == "matched"
    assert [e["id"] for e in same_resp.json()["entries"]] == [str(later_xfer.pk)]
    assert same_resp.json()["entry_count"] == 1
    assert same_resp.json()["hints"] == []

    # 5. before_start state: ledger_balance and difference are null, no entries/hints.
    moved = make_wallet("Ví dời ngày", opened_on=date(2026, 12, 1), opening_balance="0")
    before_chk = services.create_wallet_check(
        moved.pk, mode=PRIVATE, now=NOW, balance="0", checked_on=date(2026, 12, 2)
    )
    services.update_wallet(
        moved.pk, mode=PRIVATE, now=NOW, changes={"opened_on": date(2026, 12, 5)}
    )
    assert client.get(f"/api/wallets/{moved.pk}/checks").json() == [
        {
            "id": str(before_chk.pk),
            "checked_on": "2026-12-02",
            "balance": "0",
            "state": "before_start",
            "ledger_balance": None,
            "difference": None,
        }
    ]
    assert client.get(f"/api/wallets/{moved.pk}/checks/{before_chk.pk}").json() == {
        "id": str(before_chk.pk),
        "checked_on": "2026-12-02",
        "balance": "0",
        "state": "before_start",
        "ledger_balance": None,
        "difference": None,
        "since": None,
        "entries": [],
        "entry_count": 0,
        "hints": [],
    }

    # 6. DELETE -> 204, then 404.
    assert client.delete(f"{url}/{off_data['id']}").status_code == 204
    assert client.get(f"{url}/{off_data['id']}").status_code == 404
    assert client.delete(f"{url}/{off_data['id']}").status_code == 404


def test_wallet_checks_api_errors_and_wrong_wallet_isolation() -> None:
    client = make_owner_client()
    wallet = make_wallet("Ví một", opened_on=date(2026, 6, 1), opening_balance="100000")
    other = make_wallet("Ví hai", opened_on=date(2026, 6, 1), opening_balance="100000")
    chk = services.create_wallet_check(
        wallet.pk, mode=PRIVATE, now=NOW, balance="100000", checked_on=date(2026, 12, 1)
    )

    # 400 validation errors with fixed Vietnamese messages.
    bad_balance = client.post(
        f"/api/wallets/{wallet.pk}/checks", {"balance": "abc"}, content_type=FORMAT
    )
    assert bad_balance.status_code == 400
    assert bad_balance.json() == {"detail": services.InvalidWalletAmount.public_message}

    future = client.post(
        f"/api/wallets/{wallet.pk}/checks",
        {"balance": "100000", "checked_on": "2099-01-01"},
        content_type=FORMAT,
    )
    assert future.status_code == 400
    assert future.json() == {"detail": services.InvalidCheckDate.public_message}

    before_start = client.post(
        f"/api/wallets/{wallet.pk}/checks",
        {"balance": "100000", "checked_on": "2026-05-31"},
        content_type=FORMAT,
    )
    assert before_start.status_code == 400
    assert before_start.json() == {"detail": services.CheckBeforeWalletStart.public_message}

    # Unknown extra field -> 422.
    extra = client.post(
        f"/api/wallets/{wallet.pk}/checks",
        {"balance": "100000", "extra": 1},
        content_type=FORMAT,
    )
    assert extra.status_code == 422

    # Check under another wallet's address -> 404 on both GET and DELETE, never deleted.
    assert client.get(f"/api/wallets/{other.pk}/checks/{chk.pk}").status_code == 404
    assert client.delete(f"/api/wallets/{other.pk}/checks/{chk.pk}").status_code == 404
    assert WalletCheck.objects.filter(pk=chk.pk).exists()

    # Unknown wallet and unknown check -> 404.
    missing = new_id()
    assert client.get(f"/api/wallets/{missing}/checks").status_code == 404
    assert (
        client.post(
            f"/api/wallets/{missing}/checks", {"balance": "0"}, content_type=FORMAT
        ).status_code
        == 404
    )
    assert client.get(f"/api/wallets/{wallet.pk}/checks/{missing}").status_code == 404
    assert client.delete(f"/api/wallets/{wallet.pk}/checks/{missing}").status_code == 404

    # Trashed wallet -> 404 on all four endpoints.
    vault.trash_entry(wallet.pk, mode=PRIVATE, now=NOW)
    assert client.get(f"/api/wallets/{wallet.pk}/checks").status_code == 404
    assert (
        client.post(
            f"/api/wallets/{wallet.pk}/checks", {"balance": "0"}, content_type=FORMAT
        ).status_code
        == 404
    )
    assert client.get(f"/api/wallets/{wallet.pk}/checks/{chk.pk}").status_code == 404
    assert client.delete(f"/api/wallets/{wallet.pk}/checks/{chk.pk}").status_code == 404
