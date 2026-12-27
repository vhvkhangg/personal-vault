from datetime import UTC, date, datetime
from typing import Any

import pytest

from apps.finance import selectors, services, sync_checks
from apps.finance.models import LedgerFlow, Wallet, WalletType
from apps.finance.tests.factories import (
    MARK,
    NOW,
    PRIVATE,
    PUBLIC,
    currency_id,
    make_wallet,
    wallet_args,
)
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id

pytestmark = pytest.mark.django_db


def test_finance_works_in_full_without_the_pin() -> None:
    cash = services.create_wallet(mode=PUBLIC, **wallet_args())
    bank = services.create_wallet(mode=PUBLIC, **wallet_args("Ngân hàng"))
    assert selectors.list_wallets(mode=PUBLIC) == [bank, cash]
    category = services.create_category(name=f"Chi {MARK}", flow="expense")
    entry = services.create_ledger_entry(
        mode=PUBLIC, now=NOW, flow=LedgerFlow.EXPENSE, wallet_id=cash.pk,
        category_id=category.pk, amount="1000",
    )  # fmt: skip
    services.update_ledger_entry(entry.pk, mode=PUBLIC, now=NOW, changes={"amount": "2000"})
    assert selectors.get_ledger_entry(entry.pk, mode=PUBLIC).amount == 2000
    assert selectors.get_wallet(cash.pk, mode=PUBLIC).balance == 1498000
    services.delete_ledger_entry(entry.pk, mode=PUBLIC)
    closed = services.update_wallet(bank.pk, mode=PUBLIC, now=NOW, changes={"closed": True})
    assert closed.closed
    vault.trash_entry(cash.pk, mode=PUBLIC, now=NOW)
    assert selectors.list_wallets(mode=PUBLIC) == [bank]


def test_a_wallet_cannot_be_nsfw() -> None:
    wallet = make_wallet()
    with pytest.raises(vault.KindCannotBeNsfw):
        vault.set_nsfw(wallet.pk, mode=PRIVATE, nsfw=True, now=NOW)
    wallet.refresh_from_db()
    assert wallet.nsfw is False


def test_create_wallet_validates_names_amount_date_and_text() -> None:
    with pytest.raises(vault_selectors.VaultError):
        make_wallet(names=[])
    with pytest.raises(services.InvalidWalletAmount):
        make_wallet(opening_balance="1000.5")
    with pytest.raises(services.FinanceAmountOutOfRange):
        make_wallet(opening_balance="-1000000000000000")
    with pytest.raises(vault_selectors.ReferenceNotFound):
        make_wallet(currency_id=new_id())
    with pytest.raises(services.InvalidWalletDate):
        make_wallet(opened_on=date(1899, 12, 31))
    assert not Wallet.objects.exists()
    wallet = make_wallet(
        currency_id=currency_id("USD"), opening_balance=" -12.3 ", note=f"  Vi\u0301 {MARK}  "
    )
    assert (wallet.opening_balance, wallet.opened_on, wallet.note) == (
        -1230,
        date(2026, 12, 13),
        f"Ví {MARK}",
    )
    assert vault_selectors.list_names(wallet.pk, mode=PRIVATE).get().is_primary
    assert str(wallet) == str(wallet.pk)


def test_wallet_currency_is_fixed_with_and_without_entries() -> None:
    assert not hasattr(services, "check_currency_change")
    assert not hasattr(services, "CurrencyChangeLosesDecimals")
    assert services.WalletCurrencyFixed.public_message == (
        "Tiền tệ của ví không đổi được sau khi thêm ví. "
        "Hãy thêm ví mới với tiền tệ đúng; ví chưa có giao dịch thì xóa được."
    )
    wallet = make_wallet(opened_on=date(1900, 1, 1))
    usd, vnd = currency_id("USD"), wallet.currency_id
    before, rev = SyncChange.objects.count(), wallet.rev
    with pytest.raises(services.WalletCurrencyFixed):
        services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": usd})
    wallet.refresh_from_db()
    assert (wallet.currency_id, wallet.opening_balance, wallet.rev) == (vnd, 1500000, rev)
    assert SyncChange.objects.count() == before

    same = services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": vnd})
    assert same.currency_id == vnd

    category = services.create_category(name=f"Chi {MARK}", flow="expense")
    services.create_ledger_entry(
        mode=PRIVATE,
        now=NOW,
        flow="expense",  # type: ignore[arg-type]
        wallet_id=wallet.pk,
        category_id=category.pk,
        amount="1000",
        note=MARK,
    )
    before_with_entry, rev_with_entry = SyncChange.objects.count(), same.rev
    with pytest.raises(services.WalletCurrencyFixed):
        services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": usd})
    wallet.refresh_from_db()
    assert (wallet.currency_id, wallet.rev) == (vnd, rev_with_entry)
    assert SyncChange.objects.count() == before_with_entry
    assert (
        services.update_wallet(
            wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": vnd, "note": f"Mới {MARK}"}
        ).currency_id
        == vnd
    )


@pytest.mark.parametrize(
    ("changes", "error"),
    [
        ({"opened_on": date(2101, 1, 1)}, services.InvalidWalletDate),
        ({"wallet_type": "wrong"}, services.InvalidWalletValue),
        ({"closed": "false"}, services.InvalidWalletValue),
        ({"currency": None}, services.InvalidWalletValue),
        ({"note": None}, services.InvalidWalletValue),
        ({"opening_balance": None}, services.InvalidWalletAmount),
        ({"unknown": "x"}, services.InvalidWalletValue),
    ],
)
def test_wallet_update_refuses_invalid_patches(
    changes: dict[str, Any], error: type[Exception]
) -> None:
    wallet = make_wallet()
    before = SyncChange.objects.count()
    with pytest.raises(error):
        services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes=changes)
    assert SyncChange.objects.count() == before


def test_empty_wallet_patch_keeps_rev() -> None:
    wallet = make_wallet()
    count = SyncChange.objects.count()
    assert services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={}).rev == wallet.rev
    assert SyncChange.objects.count() == count


def test_wallet_order_and_filters_use_visible_live_rows() -> None:
    a, d, da = (make_wallet(name) for name in ("Áo", "Dừa", "Đậu"))
    bank = make_wallet("An", wallet_type=WalletType.BANK, currency_id=currency_id("USD"))
    old = make_wallet("B")
    services.update_wallet(old.pk, mode=PRIVATE, now=NOW, changes={"closed": True})
    trashed = make_wallet("C")
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    with pytest.raises(vault_selectors.EntryNotFound):
        selectors.get_wallet(trashed.pk, mode=PRIVATE)
    group = vault.create_group(mode=PRIVATE, name=f"Nhóm {MARK}")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name=f"Tag {MARK}")
    vault.tag_entry(bank.pk, tag.pk, mode=PRIVATE, now=NOW)
    assert selectors.list_wallets(mode=PRIVATE) == [a, d, da, bank, old]
    assert selectors.list_wallets(mode=PRIVATE, wallet_type=WalletType.BANK) == [bank]
    assert selectors.list_wallets(mode=PRIVATE, currency_id=bank.currency_id) == [bank]
    assert selectors.list_wallets(mode=PRIVATE, closed=True) == [old]
    assert selectors.list_wallets(mode=PRIVATE, tag_ids=[tag.pk]) == [bank]
    assert selectors.list_wallets(mode=PUBLIC, tag_ids=[tag.pk]) == [bank]


def test_writes_to_a_trashed_or_unknown_wallet_change_nothing() -> None:
    trashed = make_wallet()
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    changes = SyncChange.objects.count()
    for identifier in (trashed.pk, new_id()):
        with pytest.raises(vault_selectors.EntryNotFound):
            services.update_wallet(identifier, mode=PUBLIC, now=NOW, changes={"closed": True})
    assert SyncChange.objects.count() == changes


@pytest.mark.parametrize(
    ("clock_utc", "today", "tomorrow"),
    [
        # 23:30 Vietnam time (16:30 UTC) on 2026-12-13
        (datetime(2026, 12, 13, 16, 30, tzinfo=UTC), date(2026, 12, 13), date(2026, 12, 14)),
        # 00:30 Vietnam time (17:30 UTC on Dec 13) -> already 2026-12-14 in Vietnam
        (datetime(2026, 12, 13, 17, 30, tzinfo=UTC), date(2026, 12, 14), date(2026, 12, 15)),
    ],
)
def test_wallet_opened_on_refuses_days_after_today_in_vietnam_time(
    clock_utc: datetime, today: date, tomorrow: date
) -> None:
    assert services.WalletDateAfterToday.public_message == "Ngày bắt đầu không được sau hôm nay."
    with pytest.raises(services.WalletDateAfterToday):
        make_wallet("Ví tương lai", now=clock_utc, opened_on=tomorrow)
    assert not Wallet.objects.exists()

    wallet = make_wallet("Ví hôm nay", now=clock_utc, opened_on=today)
    assert wallet.opened_on == today
    before = SyncChange.objects.count()
    with pytest.raises(services.WalletDateAfterToday):
        services.update_wallet(
            wallet.pk, mode=PRIVATE, now=clock_utc, changes={"opened_on": tomorrow}
        )
    assert SyncChange.objects.count() == before


def test_wallet_received_with_future_date_allows_other_edits_and_unchanged_date() -> None:
    future = date(2026, 12, 20)
    later_future = date(2026, 12, 21)
    wallet = make_wallet("Ví nhận")
    Wallet.objects.filter(pk=wallet.pk).update(opened_on=future)
    wallet.refresh_from_db()

    # A received wallet is not checked against today.
    sync_checks.check_received_wallet(wallet)

    # Editing another field works whether opened_on is omitted or sent unchanged.
    edited = services.update_wallet(
        wallet.pk, mode=PRIVATE, now=NOW, changes={"note": f"Sửa {MARK}"}
    )
    assert (edited.opened_on, edited.note) == (future, f"Sửa {MARK}")
    same_date = services.update_wallet(
        wallet.pk, mode=PRIVATE, now=NOW, changes={"opened_on": future, "note": f"Giữ ngày {MARK}"}
    )
    assert (same_date.opened_on, same_date.note) == (future, f"Giữ ngày {MARK}")

    # Moving opened_on to another future date is refused; moving to today passes.
    with pytest.raises(services.WalletDateAfterToday):
        services.update_wallet(
            wallet.pk, mode=PRIVATE, now=NOW, changes={"opened_on": later_future}
        )
    moved_today = services.update_wallet(
        wallet.pk, mode=PRIVATE, now=NOW, changes={"opened_on": date(2026, 12, 13)}
    )
    assert moved_today.opened_on == date(2026, 12, 13)
