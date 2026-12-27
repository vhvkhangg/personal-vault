from datetime import date
from typing import Any

import pytest
from django.db import IntegrityError, transaction

from apps.finance import selectors, services
from apps.finance.models import CategoryFlow, LedgerEntry, LedgerFlow
from apps.finance.tests.factories import (
    MARK,
    NOW,
    PRIVATE,
    PUBLIC,
    currency_id,
    make_category,
    make_wallet,
    receive_ledger_entry,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import SyncChange
from shared.ids import new_id
from shared.privacy import PrivacyMode

pytestmark = pytest.mark.django_db
TODAY = date(2026, 12, 13)
YESTERDAY = date(2026, 12, 12)


@pytest.fixture
def expense() -> dict[str, Any]:
    return {
        "flow": LedgerFlow.EXPENSE,
        "wallet_id": make_wallet(opened_on=YESTERDAY).pk,
        "category_id": make_category().pk,
        "amount": "45000",
        "note": f"Chi thử {MARK}",
    }


def _add(expense: dict[str, Any], **overrides: Any) -> LedgerEntry:
    return services.create_ledger_entry(mode=PRIVATE, now=NOW, **(expense | overrides))


def _transfer(expense: dict[str, Any], **overrides: Any) -> LedgerEntry:
    return _add(expense, **({"flow": LedgerFlow.TRANSFER, "category_id": None} | overrides))


def _edit(entry: LedgerEntry, **changes: object) -> LedgerEntry:
    return services.update_ledger_entry(entry.pk, mode=PRIVATE, now=NOW, changes=changes)


def test_ledger_defaults_to_vietnam_today_and_normalizes_note(expense: dict[str, Any]) -> None:
    entry = _add(expense, note=f"  Ca\u0300 phê {MARK}  ")
    assert (entry.amount, entry.occurred_on, entry.note) == (45000, TODAY, f"Cà phê {MARK}")
    assert entry.pk.version == 7
    assert str(entry) == str(entry.pk)
    assert vault_reads.record_label("finance.ledgerentry") == "Giao dịch"
    with pytest.raises(services.InvalidLedgerNote):
        _add(expense, note="a" * 201)


@pytest.mark.parametrize("amount", ["0", "-1", "1.5", "1.500.000", ""])
def test_ledger_refuses_invalid_amounts(expense: dict[str, Any], amount: object) -> None:
    with pytest.raises(services.InvalidLedgerAmount):
        _add(expense, amount=amount)


def test_ledger_currency_precision_and_bound(expense: dict[str, Any]) -> None:
    usd = make_wallet(currency_id=currency_id("USD"))
    assert _add(expense, wallet_id=usd.pk, amount="1.23").amount == 123
    with pytest.raises(services.InvalidLedgerAmount):
        _add(expense, wallet_id=usd.pk, amount="1.234")
    with pytest.raises(services.FinanceAmountOutOfRange) as exc:
        _add(expense, amount="1000000000000000")
    assert exc.value.public_message == "Số tiền quá lớn."


def test_ledger_validates_shape(expense: dict[str, Any]) -> None:
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)
    other = make_wallet("Ví nhận")
    for changes in (
        {"category_id": income.pk},
        {"flow": LedgerFlow.INCOME, "category_id": None},
        {"flow": LedgerFlow.TRANSFER, "to_wallet_id": other.pk},
    ):
        with pytest.raises(services.InvalidLedgerCategory):
            _add(expense, **changes)
    with pytest.raises(services.InvalidTransfer):
        _add(expense, to_wallet_id=other.pk)
    with pytest.raises(services.InvalidTransfer):
        _add(expense, to_amount="1")
    for destination in (None, expense["wallet_id"]):
        with pytest.raises(services.InvalidTransfer):
            _transfer(expense, to_wallet_id=destination)


def test_ledger_requires_transfer_amounts_per_currency(expense: dict[str, Any]) -> None:
    same, usd = make_wallet("Ví nhận"), make_wallet("Ví USD", currency_id=currency_id("USD"))
    assert _transfer(expense, to_wallet_id=same.pk).to_amount == 45000
    assert _transfer(expense, to_wallet_id=same.pk, to_amount="45000").to_amount == 45000
    with pytest.raises(services.TransferAmountMismatch):
        _transfer(expense, to_wallet_id=same.pk, to_amount="44999")
    with pytest.raises(services.TransferAmountNeeded):
        _transfer(expense, to_wallet_id=usd.pk)
    with pytest.raises(services.InvalidLedgerAmount):
        _transfer(expense, to_wallet_id=usd.pk, to_amount="1.123")
    assert _transfer(expense, to_wallet_id=usd.pk, to_amount="1.77").to_amount == 177


def test_ledger_date_respects_today_and_both_wallets(expense: dict[str, Any]) -> None:
    with pytest.raises(services.InvalidLedgerDateRange):
        _add(expense, occurred_on=date(1899, 12, 31))
    with pytest.raises(services.InvalidLedgerDate):
        _add(expense, occurred_on=date(2026, 12, 14))
    with pytest.raises(services.LedgerBeforeWalletStart):
        _add(expense, occurred_on=date(2026, 12, 11))
    other = make_wallet("Ví bắt đầu hôm nay", opened_on=TODAY)
    with pytest.raises(services.LedgerBeforeWalletStart):
        _transfer(expense, to_wallet_id=other.pk, occurred_on=YESTERDAY)


def test_ledger_resolves_missing_and_trashed_links(expense: dict[str, Any]) -> None:
    with pytest.raises(vault_reads.EntryNotFound):
        _add(expense, wallet_id=new_id(), flow="unknown")
    with pytest.raises(selectors.CategoryNotFound):
        _add(expense, category_id=new_id())
    other = make_wallet("Ví trong thùng rác")
    vault.trash_entry(other.pk, mode=PRIVATE, now=NOW)
    with pytest.raises(vault_reads.EntryNotFound):
        _transfer(expense, to_wallet_id=other.pk)


@pytest.mark.parametrize("side", ["wallet", "to_wallet"])
def test_closed_wallet_blocks_create_change_and_delete(expense: dict[str, Any], side: str) -> None:
    other = make_wallet("Ví nhận")
    entry = _transfer(expense, to_wallet_id=other.pk)
    closed_id = expense["wallet_id"] if side == "wallet" else other.pk
    services.update_wallet(closed_id, mode=PRIVATE, now=NOW, changes={"closed": True})
    with pytest.raises(services.WalletClosed):
        _transfer(expense, to_wallet_id=other.pk)
    with pytest.raises(services.WalletClosed):
        _edit(entry, note=f"Thử {MARK}")
    with pytest.raises(services.WalletClosed):
        services.delete_ledger_entry(entry.pk, mode=PRIVATE)
    replacement = make_wallet("Ví khác")
    fresh = _add(expense, wallet_id=replacement.pk)
    with pytest.raises(services.WalletClosed):
        _edit(fresh, wallet=closed_id)


def test_wallet_guards_include_hidden_transfers_and_earliest_date(expense: dict[str, Any]) -> None:
    wallet = selectors.get_wallet(expense["wallet_id"], mode=PRIVATE)
    other = make_wallet("Ví nhận", opened_on=YESTERDAY)
    for source, hidden in [(other, wallet), (wallet, other)]:
        # Build the state the way it can still arise: hidden trashed empty, then entries arrive.
        vault.trash_entry(hidden.pk, mode=PRIVATE, now=NOW)
        first = receive_ledger_entry(
            flow=LedgerFlow.TRANSFER,
            wallet=wallet,
            amount=45000,
            to_wallet=other,
            to_amount=45000,
            occurred_on=YESTERDAY,
        )
        second = receive_ledger_entry(
            flow=LedgerFlow.TRANSFER,
            wallet=wallet,
            amount=45000,
            to_wallet=other,
            to_amount=45000,
            occurred_on=TODAY,
        )
        with pytest.raises(services.WalletCurrencyFixed):
            services.update_wallet(
                source.pk, mode=PRIVATE, now=NOW, changes={"currency": currency_id("USD")}
            )
        with pytest.raises(services.WalletStartAfterEntries):
            services.update_wallet(source.pk, mode=PRIVATE, now=NOW, changes={"opened_on": TODAY})
        unchanged = services.update_wallet(
            source.pk, mode=PRIVATE, now=NOW, changes={"opened_on": YESTERDAY}
        )
        assert unchanged.opened_on == YESTERDAY
        vault.restore_entry(hidden.pk, mode=PRIVATE, now=NOW)
        services.delete_ledger_entry(first.pk, mode=PRIVATE)
        services.delete_ledger_entry(second.pk, mode=PRIVATE)

    unused = make_wallet("Ví chưa dùng")
    with pytest.raises(services.WalletCurrencyFixed):
        services.update_wallet(
            unused.pk, mode=PRIVATE, now=NOW, changes={"currency": currency_id("USD")}
        )


def test_wallet_with_entries_cannot_be_trashed_or_purged(expense: dict[str, Any]) -> None:
    assert services.WalletHasEntries.public_message == (
        "Ví đã có giao dịch nên không xóa được, vì số dư các ví khác sẽ sai. "
        'Không dùng nữa thì đánh dấu "Đã đóng" ở ví.'
    )
    wallet = selectors.get_wallet(expense["wallet_id"], mode=PRIVATE)
    other = make_wallet("Ví nhận", opened_on=YESTERDAY)
    empty = make_wallet("Ví trống", opened_on=YESTERDAY)
    vault.trash_entry(empty.pk, mode=PRIVATE, now=NOW)
    assert empty.pk not in {w.pk for w in selectors.list_wallets(mode=PRIVATE)}

    # Expense blocks trashing its wallet until deleted.
    entry = _add(expense)
    with pytest.raises(services.WalletHasEntries):
        vault.trash_entry(wallet.pk, mode=PRIVATE, now=NOW)
    services.delete_ledger_entry(entry.pk, mode=PRIVATE)

    # Transfer blocks trashing both source and target until deleted.
    move = _transfer(expense, to_wallet_id=other.pk)
    with pytest.raises(services.WalletHasEntries):
        vault.trash_entry(wallet.pk, mode=PRIVATE, now=NOW)
    with pytest.raises(services.WalletHasEntries):
        vault.trash_entry(other.pk, mode=PRIVATE, now=NOW)
    services.delete_ledger_entry(move.pk, mode=PRIVATE)
    vault.trash_entry(other.pk, mode=PRIVATE, now=NOW)

    # Hidden transfer (other wallet trashed, entry received from peer) still blocks the live side,
    # and blocks purge / empty_trash on the trashed wallet while purging other entries.
    received = receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=wallet,
        amount=45000,
        to_wallet=other,
        to_amount=45000,
        occurred_on=TODAY,
    )
    with pytest.raises(services.WalletHasEntries):
        vault.trash_entry(wallet.pk, mode=PRIVATE, now=NOW)
    with pytest.raises(services.WalletHasEntries):
        vault.purge_entry(other.pk, mode=PRIVATE)

    from apps.fiction.models import FictionFormat
    from apps.fiction.services import create_fiction
    from apps.vault.models import NameLanguage

    story = create_fiction(
        mode=PRIVATE,
        now=NOW,
        names=[vault.NewName("Truyện thử xóa", NameLanguage.VI)],
        format=FictionFormat.TEXT,
    )
    vault.trash_entry(story.pk, mode=PRIVATE, now=NOW)
    vault.empty_trash(mode=PRIVATE)
    # `empty` wallet and `story` (other kind) are purged; `other` wallet with entry stays.
    assert LedgerEntry.objects.filter(pk=received.pk).exists()
    assert vault_reads.get_trashed_entry(other.pk, mode=PRIVATE).pk == other.pk
    with pytest.raises(vault_reads.EntryNotFound):
        vault_reads.get_trashed_entry(empty.pk, mode=PRIVATE)
    with pytest.raises(vault_reads.EntryNotFound):
        vault_reads.get_trashed_entry(story.pk, mode=PRIVATE)

    # Restoring, deleting the entry, then trashing & purging works.
    vault.restore_entry(other.pk, mode=PRIVATE, now=NOW)
    services.delete_ledger_entry(received.pk, mode=PRIVATE)
    vault.trash_entry(wallet.pk, mode=PRIVATE, now=NOW)
    vault.purge_entry(wallet.pk, mode=PRIVATE)


def test_category_children_take_precedence_over_entries(expense: dict[str, Any]) -> None:
    parent = expense["category_id"]
    child = make_category("Con thử", parent_id=parent)
    entry = _add(expense)
    with pytest.raises(services.CategoryInUse):
        services.delete_category(parent)
    services.delete_category(child.pk)
    with pytest.raises(services.CategoryHasEntries):
        services.delete_category(parent)
    another = make_category("Nhóm mới")
    renamed = services.update_category(
        parent, changes={"name": f"Đổi tên {MARK}", "parent": another.pk}
    )
    assert renamed.parent_id == another.pk
    assert selectors.get_ledger_entry(entry.pk, mode=PRIVATE).category_id == renamed.pk


def test_patch_same_currency_transfer_copies_the_new_amount(expense: dict[str, Any]) -> None:
    target = make_wallet("Ví nhận")
    entry = _transfer(expense, to_wallet_id=target.pk)
    changed = _edit(entry, amount="50000")
    assert (changed.amount, changed.to_amount) == (50000, 50000)
    changed.refresh_from_db()
    assert (changed.amount, changed.to_amount) == (50000, 50000)
    with pytest.raises(services.TransferAmountMismatch):
        _edit(changed, amount="55000", to_amount="50000")


def test_patch_transfer_to_same_currency_derives_the_destination_amount(
    expense: dict[str, Any],
) -> None:
    usd = make_wallet("Ví USD", currency_id=currency_id("USD"))
    vnd = make_wallet("Ví VND")
    entry = _transfer(expense, to_wallet_id=usd.pk, to_amount="1.75")
    changed = _edit(entry, to_wallet=vnd.pk)
    assert (changed.to_wallet_id, changed.amount, changed.to_amount) == (vnd.pk, 45000, 45000)


def test_patch_checks_merged_fields_and_empty_patch_does_not_write(expense: dict[str, Any]) -> None:
    usd = make_wallet("Ví USD", currency_id=currency_id("USD"))
    entry = _transfer(expense, to_wallet_id=usd.pk, to_amount="1.75")
    before = SyncChange.objects.count()
    assert _edit(entry).rev == entry.rev
    assert SyncChange.objects.count() == before
    with pytest.raises(services.InvalidLedgerDate):
        _edit(entry, occurred_on=None)
    with pytest.raises(services.InvalidLedgerValue):
        _edit(entry, currency=usd.currency_id)
    with pytest.raises(services.InvalidLedgerValue):
        _edit(entry, amount=None)
    with pytest.raises(services.InvalidLedgerValue):
        _edit(entry, occurred_on="2026-12-13")
    another_usd = make_wallet("Ví USD khác", currency_id=currency_id("USD"))
    with pytest.raises(services.LedgerAmountNeeded):
        _edit(entry, wallet=another_usd.pk)
    other = make_wallet("Ví EUR", currency_id=currency_id("EUR"))
    with pytest.raises(services.LedgerAmountNeeded):
        _edit(entry, to_wallet=other.pk)
    with pytest.raises(services.InvalidLedgerCategory):
        _edit(entry, flow="expense")
    with pytest.raises(services.InvalidTransfer):
        _edit(entry, flow="expense", category=expense["category_id"])
    changed = _edit(
        entry, flow="expense", category=expense["category_id"], to_wallet=None, to_amount=None
    )
    assert (changed.flow, changed.amount, changed.to_wallet_id, changed.to_amount) == (
        "expense",
        45000,
        None,
        None,
    )
    assert _edit(changed, wallet=usd.pk, amount="1.25").amount == 125
    assert _edit(changed, note=f"Chỉ sửa ghi chú {MARK}").wallet_id == usd.pk


def test_balance_uses_live_entries_and_restores_transfers_on_both_sides(
    expense: dict[str, Any],
) -> None:
    wallet = selectors.get_wallet(expense["wallet_id"], mode=PRIVATE)
    usd = make_wallet("Ví USD", currency_id=currency_id("USD"), opening_balance="100")
    income = make_category("Thu thử", flow=CategoryFlow.INCOME)
    _add(expense)
    _add(expense, flow="income", category_id=income.pk, amount="50000")
    # Trash `usd` while empty, then receive transfers from the other machine.
    vault.trash_entry(usd.pk, mode=PRIVATE, now=NOW)
    receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=wallet,
        amount=25400,
        to_wallet=usd,
        to_amount=100,
        occurred_on=TODAY,
    )
    receive_ledger_entry(
        flow=LedgerFlow.TRANSFER,
        wallet=usd,
        amount=200,
        to_wallet=wallet,
        to_amount=50800,
        occurred_on=TODAY,
    )

    def balance(pk: Any) -> int:
        return selectors.get_wallet(pk, mode=PRIVATE).balance

    assert balance(wallet.pk) == 1505000
    assert not selectors.list_ledger_entries(mode=PRIVATE, wallet_id=usd.pk).exists()
    vault.restore_entry(usd.pk, mode=PRIVATE, now=NOW)
    assert (balance(wallet.pk), balance(usd.pk)) == (1530400, 9900)


def test_ledger_list_order_and_filters(expense: dict[str, Any]) -> None:
    root = expense["category_id"]
    child = make_category("Con thử", parent_id=root)
    older = _add(expense, occurred_on=YESTERDAY)
    same = _add(expense, category_id=child.pk)
    other = make_wallet("Ví nhận")
    latest = _transfer(expense, to_wallet_id=other.pk)

    def entries(**filters: Any) -> list[LedgerEntry]:
        return list(selectors.list_ledger_entries(mode=PRIVATE, **filters))

    assert entries() == [latest, same, older]
    assert entries(wallet_id=other.pk) == [latest]
    assert entries(wallet_id=expense["wallet_id"]) == [latest, same, older]
    assert entries(flow=LedgerFlow.EXPENSE) == entries(category_id=root) == [same, older]
    assert entries(category_id=child.pk) == [same]
    assert entries(date_from=TODAY) == [latest, same]
    assert entries(date_to=YESTERDAY) == [older]


def test_the_ledger_reads_the_same_without_the_pin(expense: dict[str, Any]) -> None:
    entry = _add(expense)
    for mode in (PUBLIC, PRIVATE):
        rows = selectors.ledger_rows(mode=mode)
        assert list(rows) == [entry]
        assert list(selectors.filter_ledger_wallet(rows, expense["wallet_id"])) == [entry]
        assert list(selectors.filter_ledger_category(rows, expense["category_id"])) == [entry]
        assert selectors.wallet_rows(mode=mode).count() == 1
        with pytest.raises(selectors.LedgerEntryNotFound):
            selectors.get_ledger_entry(new_id(), mode=mode)


def test_ledger_has_its_own_revision_chain(expense: dict[str, Any]) -> None:
    wallet = selectors.get_wallet(expense["wallet_id"], mode=PRIVATE)
    entry = _add(expense)
    updated = _edit(entry, amount="50000")
    services.delete_ledger_entry(entry.pk, mode=PRIVATE)
    rows = list(SyncChange.objects.filter(entity_id=entry.pk).order_by("pk"))
    assert [row.entity for row in rows] == ["finance.ledgerentry"] * 3
    assert [row.operation for row in rows] == ["upsert", "upsert", "tombstone"]
    assert [row.base_rev for row in rows] == [None, entry.rev, updated.rev]
    assert [row.rev for row in rows[:2]] == [entry.rev, updated.rev]
    assert selectors.get_wallet(wallet.pk, mode=PRIVATE).rev == wallet.rev


@pytest.mark.parametrize("mode", [PUBLIC, PRIVATE])
@pytest.mark.parametrize("source_trashed", [False, True])
@pytest.mark.parametrize("target", ["none", "live", "trashed"])
def test_ledger_visibility_requires_all_named_wallets(
    expense: dict[str, Any], mode: PrivacyMode, source_trashed: bool, target: str
) -> None:
    wallet = selectors.get_wallet(expense["wallet_id"], mode=PRIVATE)
    category = selectors.get_category(expense["category_id"])
    other = None if target == "none" else make_wallet("Ví nhận")
    if source_trashed:
        vault.trash_entry(wallet.pk, mode=PRIVATE, now=NOW)
    if target == "trashed" and other is not None:
        vault.trash_entry(other.pk, mode=PRIVATE, now=NOW)
    if target == "none":
        entry = receive_ledger_entry(
            flow=LedgerFlow.EXPENSE,
            wallet=wallet,
            amount=45000,
            category=category,
            occurred_on=TODAY,
        )
    else:
        entry = receive_ledger_entry(
            flow=LedgerFlow.TRANSFER,
            wallet=wallet,
            amount=45000,
            to_wallet=other,
            to_amount=45000,
            occurred_on=TODAY,
        )
    assert selectors.ledger_rows(mode=mode).filter(pk=entry.pk).exists() == (
        not source_trashed and target != "trashed"
    )


@pytest.mark.parametrize(
    ("updates", "constraint"),
    [
        ({"amount": 0}, "finance_ledger_positive"),
        ({"to_amount": -1}, "finance_ledger_positive"),
        ({"amount": 10**15}, "finance_ledger_amount_limit"),
        ({"to_amount": 10**15}, "finance_ledger_amount_limit"),
        ({"category": None}, "finance_ledger_category"),
        ({"to_amount": 1}, "finance_ledger_transfer"),
        ({"occurred_on": date(1899, 12, 31)}, "finance_ledger_occurred_on_range"),
        ({"occurred_on": date(2101, 1, 1)}, "finance_ledger_occurred_on_range"),
    ],
)
def test_database_rejects_invalid_ledger_rows(
    expense: dict[str, Any], updates: dict[str, object], constraint: str
) -> None:
    entry = _add(expense)
    with pytest.raises(IntegrityError, match=constraint), transaction.atomic():
        LedgerEntry.objects.filter(pk=entry.pk).update(**updates)


def test_database_rejects_transfer_to_itself(expense: dict[str, Any]) -> None:
    other = make_wallet("Ví nhận")
    transfer = _transfer(expense, to_wallet_id=other.pk)
    with (
        pytest.raises(IntegrityError, match="finance_ledger_distinct_wallets"),
        transaction.atomic(),
    ):
        LedgerEntry.objects.filter(pk=transfer.pk).update(to_wallet=transfer.wallet_id)


def test_patch_same_currency_transfer_to_cross_currency_requires_to_amount(
    expense: dict[str, Any],
) -> None:
    vnd_target = make_wallet("Ví VND nhận")
    usd_one = make_wallet("Ví USD 1", currency_id=currency_id("USD"))
    usd_two = make_wallet("Ví USD 2", currency_id=currency_id("USD"))
    eur = make_wallet("Ví EUR", currency_id=currency_id("EUR"))
    entry = _transfer(expense, to_wallet_id=vnd_target.pk, amount="1000000")
    before = SyncChange.objects.count()

    # Changing source OR destination from one currency to two requires TransferAmountNeeded.
    with pytest.raises(services.TransferAmountNeeded):
        _edit(entry, wallet=usd_one.pk, amount="100.00")
    with pytest.raises(services.TransferAmountNeeded):
        _edit(entry, to_wallet=usd_one.pk)
    entry.refresh_from_db()
    assert (entry.wallet_id, entry.to_wallet_id, entry.amount, entry.to_amount) == (
        expense["wallet_id"],
        vnd_target.pk,
        1000000,
        1000000,
    )
    assert SyncChange.objects.count() == before

    # Changing destination of an already cross-currency transfer keeps LedgerAmountNeeded.
    to_usd = _edit(entry, to_wallet=usd_one.pk, to_amount="40.00")
    assert (to_usd.to_wallet_id, to_usd.amount, to_usd.to_amount) == (usd_one.pk, 1000000, 4000)
    with pytest.raises(services.LedgerAmountNeeded):
        _edit(to_usd, to_wallet=eur.pk)

    same_again = _edit(to_usd, to_wallet=vnd_target.pk)
    cross = _edit(same_again, wallet=usd_one.pk, amount="100.00", to_amount="2540000")
    assert (cross.wallet_id, cross.amount, cross.to_amount) == (usd_one.pk, 10000, 2540000)

    # Switching source to another USD wallet keeps the owner's VND destination amount.
    switched = _edit(cross, wallet=usd_two.pk)
    assert (switched.wallet_id, switched.amount, switched.to_amount) == (usd_two.pk, 10000, 2540000)
