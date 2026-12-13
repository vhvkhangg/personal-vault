from datetime import date
from typing import Any, cast

import pytest

from apps.finance import selectors, services
from apps.finance.models import Wallet, WalletType
from apps.finance.tests.factories import (
    CANARY,
    NOW,
    PRIVATE,
    PUBLIC,
    currency_id,
    make_wallet,
    wallet_args,
)
from apps.vault import selectors as vault_selectors
from apps.vault import services as vault
from apps.vault.models import Entry, SyncChange
from apps.vault.sensitivity import effective_sensitivity
from apps.vault.services.entries import PublicPinNotAllowed
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db


@pytest.mark.parametrize("override", [None, Sensitivity.PUBLIC, Sensitivity.PRIVATE])
@pytest.mark.parametrize("nsfw", [False, True])
def test_wallet_is_always_private(override: Sensitivity | None, nsfw: bool) -> None:
    wallet = make_wallet()
    Entry.objects.filter(pk=wallet.pk).update(sensitivity_override=override, nsfw=nsfw)
    wallet.refresh_from_db()
    assert effective_sensitivity(wallet) is Sensitivity.PRIVATE
    assert selectors.list_wallets(mode=PUBLIC) == []
    with pytest.raises(vault_selectors.EntryNotFound):
        vault_selectors.get_entry(wallet.pk, mode=PUBLIC)


def test_wallet_refuses_public_pin() -> None:
    wallet = make_wallet()
    with pytest.raises(PublicPinNotAllowed):
        vault.set_sensitivity(
            wallet.pk, mode=PRIVATE, override=Sensitivity.PUBLIC, nsfw=False, now=NOW
        )
    wallet.refresh_from_db()
    assert wallet.sensitivity_override is None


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
        currency_id=currency_id("USD"), opening_balance=" -12.3 ", note=f"  Vi\u0301 {CANARY}  "
    )
    assert (wallet.opening_balance, wallet.opened_on, wallet.note) == (
        -1230,
        date(2026, 12, 13),
        f"Ví {CANARY}",
    )
    assert vault_selectors.list_names(wallet.pk, mode=PRIVATE).get().is_primary
    assert str(wallet) == str(wallet.pk)


def test_wallet_currency_changes_are_atomic() -> None:
    wallet = make_wallet(opened_on=date(1900, 1, 1))
    usd, vnd = currency_id("USD"), wallet.currency_id
    wallet = services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": usd})
    assert (wallet.currency_id, wallet.opening_balance) == (usd, 150000000)
    wallet = services.update_wallet(
        wallet.pk, mode=PRIVATE, now=NOW, changes={"opening_balance": "12.34"}
    )
    rev = wallet.rev
    with pytest.raises(services.CurrencyChangeLosesDecimals):
        services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": vnd})
    wallet.refresh_from_db()
    assert (wallet.currency_id, wallet.opening_balance, wallet.rev) == (usd, 1234, rev)
    saved = services.update_wallet(
        wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": vnd, "opening_balance": "12"}
    )
    assert (saved.currency_id, saved.opening_balance) == (vnd, 12)


@pytest.mark.parametrize(("amount", "expected"), [("1500000.00", 1500000), ("-12.00", -12)])
def test_switching_to_fewer_minor_units_keeps_exact_amounts(amount: str, expected: int) -> None:
    wallet = make_wallet(currency_id=currency_id("USD"), opening_balance=amount)
    vnd = currency_id("VND")
    changed = services.update_wallet(wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": vnd})
    assert (changed.opening_balance, changed.currency_id) == (expected, vnd)


def test_switching_currency_refuses_a_balance_that_would_overflow() -> None:
    wallet = make_wallet(opening_balance=str(10**13))
    known = SyncChange.objects.count()
    with pytest.raises(services.FinanceAmountOutOfRange):
        services.update_wallet(
            wallet.pk, mode=PRIVATE, now=NOW, changes={"currency": currency_id("USD")}
        )
    assert selectors.get_wallet(wallet.pk, mode=PRIVATE).rev == wallet.rev
    assert SyncChange.objects.count() == known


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
    group = vault.create_group(mode=PRIVATE, name=f"Nhóm {CANARY}")
    tag = vault.create_tag(group.pk, mode=PRIVATE, name=f"Tag {CANARY}")
    vault.tag_entry(bank.pk, tag.pk, mode=PRIVATE, now=NOW)
    assert selectors.list_wallets(mode=PRIVATE) == [a, d, da, bank, old]
    assert selectors.list_wallets(mode=PRIVATE, wallet_type=WalletType.BANK) == [bank]
    assert selectors.list_wallets(mode=PRIVATE, currency_id=bank.currency_id) == [bank]
    assert selectors.list_wallets(mode=PRIVATE, closed=True) == [old]
    assert selectors.list_wallets(mode=PRIVATE, tag_ids=[tag.pk]) == [bank]
    unknown = cast(PrivacyMode, "PRIVATE")  # only a resolved enum enables PRIVATE
    assert selectors.list_wallets(mode=unknown, tag_ids=[tag.pk]) == []
    with pytest.raises(vault_selectors.EntryNotFound):
        selectors.get_wallet(a.pk, mode=PUBLIC)


def test_public_wallet_writes_refuse_before_resolving_currency_or_wallet_id() -> None:
    live, trashed = make_wallet(), make_wallet()
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=NOW)
    changes = SyncChange.objects.count()
    for identifier in (live.pk, trashed.pk, new_id()):
        with pytest.raises(services.FinanceNeedsPrivateMode):
            services.update_wallet(identifier, mode=PUBLIC, now=NOW, changes={"currency": new_id()})
    for identifier in (live.currency_id, new_id()):
        with pytest.raises(services.FinanceNeedsPrivateMode):
            services.create_wallet(mode=PUBLIC, **wallet_args(currency_id=identifier))
    assert SyncChange.objects.count() == changes
