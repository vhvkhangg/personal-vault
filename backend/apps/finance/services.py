"""Finance writes. Nothing here is NSFW, so every write works without the PIN; `mode` is
taken only where a wallet or a reference row is looked up through a mode-aware selector."""

import unicodedata
from collections.abc import Mapping, Sequence
from datetime import date, datetime
from typing import TypedDict, cast
from uuid import UUID

from django.db import IntegrityError, transaction
from django.db.models import ProtectedError
from django.utils import timezone

from apps.finance import duplicates, selectors
from apps.finance.models import (
    AMOUNT_LIMIT_MESSAGE,
    CATEGORY_NAME_MAX_LENGTH,
    DUPLICATE_CATEGORY_MESSAGE,
    FIRST_OPENED_ON,
    LAST_OPENED_ON,
    LEDGER_AMOUNT_MESSAGE,
    LEDGER_CATEGORY_MESSAGE,
    LEDGER_DATE_RANGE_MESSAGE,
    LEDGER_TRANSFER_MESSAGE,
    NOTE_MAX_LENGTH,
    WALLET_DATE_RANGE_MESSAGE,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    Wallet,
    WalletCheck,
    WalletType,
)
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.models import Currency
from shared.ids import next_rev
from shared.money import AmountOutOfRange, InvalidAmount, format_amount, parse_amount
from shared.privacy import PrivacyMode

WALLET_FIELDS = ("wallet_type", "currency", "opening_balance", "opened_on", "closed", "note")
CATEGORY_FIELDS = ("name", "parent")
LEDGER_FIELDS = (
    "flow",
    "wallet",
    "amount",
    "category",
    "to_wallet",
    "to_amount",
    "occurred_on",
    "note",
)


class InvalidWalletValue(vault_reads.VaultError):
    public_message = "Thông tin ví không hợp lệ."


class InvalidWalletDate(vault_reads.VaultError):
    public_message = WALLET_DATE_RANGE_MESSAGE


class WalletDateAfterToday(vault_reads.VaultError):
    public_message = "Ngày bắt đầu không được sau hôm nay."


class InvalidWalletAmount(vault_reads.VaultError):
    public_message = (
        "Số tiền chỉ gồm chữ số, dấu trừ nếu âm và dấu chấm trước phần lẻ, "
        "ví dụ 1500000 hoặc -12.34. Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ."
    )


class FinanceAmountOutOfRange(vault_reads.VaultError):
    public_message = AMOUNT_LIMIT_MESSAGE


class InvalidCategoryValue(vault_reads.VaultError):
    public_message = "Thông tin danh mục không hợp lệ."


class InvalidCategoryName(vault_reads.VaultError):
    public_message = "Tên danh mục cần ít nhất một chữ hoặc số, tối đa 50 ký tự."


class DuplicateCategoryName(vault_reads.VaultError):
    public_message = DUPLICATE_CATEGORY_MESSAGE


class InvalidCategoryParent(vault_reads.VaultError):
    public_message = (
        "Danh mục cha phải là danh mục cấp trên cùng loại Thu/Chi; "
        "danh mục đang có danh mục con thì không chuyển vào danh mục khác."
    )


class CategoryInUse(vault_reads.VaultError):
    public_message = "Danh mục còn danh mục con: chuyển hoặc xóa các danh mục con trước."


class InvalidLedgerValue(vault_reads.VaultError):
    public_message = "Thông tin giao dịch không hợp lệ."


class InvalidLedgerAmount(vault_reads.VaultError):
    public_message = LEDGER_AMOUNT_MESSAGE


class InvalidLedgerCategory(vault_reads.VaultError):
    public_message = LEDGER_CATEGORY_MESSAGE


class InvalidTransfer(vault_reads.VaultError):
    public_message = LEDGER_TRANSFER_MESSAGE


class TransferAmountMismatch(vault_reads.VaultError):
    public_message = (
        "Hai ví cùng tiền tệ nên số tiền nhận phải bằng số tiền chuyển. "
        "Phí chuyển tiền ghi thành một khoản Chi riêng."
    )


class TransferAmountNeeded(vault_reads.VaultError):
    public_message = "Hai ví khác tiền tệ: nhập số tiền ví nhận được."


class LedgerAmountNeeded(vault_reads.VaultError):
    public_message = "Ví mới khác tiền tệ: nhập lại số tiền."


class InvalidLedgerNote(vault_reads.VaultError):
    public_message = "Ghi chú tối đa 200 ký tự."


class InvalidLedgerDate(vault_reads.VaultError):
    public_message = "Ngày giao dịch không được sau hôm nay."


class InvalidLedgerDateRange(vault_reads.VaultError):
    public_message = LEDGER_DATE_RANGE_MESSAGE


class LedgerBeforeWalletStart(vault_reads.VaultError):
    public_message = (
        "Ngày giao dịch không được trước ngày bắt đầu của ví. "
        "Muốn ghi sớm hơn thì sửa ngày bắt đầu của ví."
    )


class WalletClosed(vault_reads.VaultError):
    public_message = 'Ví đã đóng: bỏ chọn "Đã đóng" ở ví rồi mới ghi, sửa hay xóa giao dịch của ví.'


class WalletCurrencyFixed(vault_reads.VaultError):
    public_message = (
        "Tiền tệ của ví không đổi được sau khi thêm ví. "
        "Hãy thêm ví mới với tiền tệ đúng; ví chưa có giao dịch thì xóa được."
    )


class WalletHasEntries(vault_reads.VaultError):
    public_message = (
        "Ví đã có giao dịch nên không xóa được, vì số dư các ví khác sẽ sai. "
        'Không dùng nữa thì đánh dấu "Đã đóng" ở ví.'
    )


class WalletStartAfterEntries(vault_reads.VaultError):
    public_message = (
        "Ví có giao dịch trước ngày này: chọn ngày bắt đầu không sau giao dịch đầu tiên của ví."
    )


class CategoryHasEntries(vault_reads.VaultError):
    public_message = (
        "Danh mục đang có giao dịch: chuyển các giao dịch đó sang danh mục khác trước. "
        "Giao dịch của ví trong thùng rác chỉ hiện lại khi lấy ví ra khỏi thùng rác."
    )


class InvalidCheckDate(vault_reads.VaultError):
    public_message = "Ngày đối chiếu không được sau hôm nay."


class CheckBeforeWalletStart(vault_reads.VaultError):
    public_message = (
        "Ngày đối chiếu không được trước ngày bắt đầu của ví. "
        "Chọn ngày sau, hoặc sửa ngày bắt đầu của ví."
    )


def _currency(currency_id: object, *, mode: PrivacyMode) -> Currency:
    if not isinstance(currency_id, UUID):
        raise InvalidWalletValue
    return cast(
        Currency,
        vault_reads.get_reference(vault_reads.ReferenceList.CURRENCY, currency_id, mode=mode),
    )


def check_opening_balance(value: object, *, currency: Currency) -> int:
    """Validate typed decimal text and return the balance in minor units."""
    if not isinstance(value, str):
        raise InvalidWalletAmount
    try:
        return parse_amount(value, minor_units=currency.minor_units)
    except InvalidAmount:
        raise InvalidWalletAmount from None
    except AmountOutOfRange:
        raise FinanceAmountOutOfRange from None


def check_opened_on(value: object, *, now: datetime) -> date:
    """Validate a supplied opening date for both the write service and admin."""
    if (
        not isinstance(value, date)
        or isinstance(value, datetime)
        or not FIRST_OPENED_ON <= value <= LAST_OPENED_ON
    ):
        raise InvalidWalletDate
    if value > timezone.localdate(now):
        raise WalletDateAfterToday
    return value


def _opened_on_or_today(value: object, *, now: datetime) -> date:
    return check_opened_on(timezone.localdate(now) if value is None else value, now=now)


def _wallet_type(value: object) -> WalletType:
    if not isinstance(value, str) or value not in WalletType.values:
        raise InvalidWalletValue
    return WalletType(value)


def _wallet_note(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidWalletValue
    return unicodedata.normalize("NFC", value).strip()


@transaction.atomic
def create_wallet(
    *, mode: PrivacyMode, now: datetime, names: Sequence[vault.NewName], wallet_type: WalletType,
    currency_id: UUID, opening_balance: str, opened_on: date | None = None, note: str = '',
) -> Wallet:  # fmt: skip
    currency = _currency(currency_id, mode=mode)
    entry_id = vault.create_named_entry(
        Wallet, mode=mode, now=now, names=names, wallet_type=_wallet_type(wallet_type),
        currency=currency,
        opening_balance=check_opening_balance(opening_balance, currency=currency),
        opened_on=_opened_on_or_today(opened_on, now=now),
        note=_wallet_note(note),
    )  # fmt: skip
    return selectors.get_wallet(entry_id, mode=mode)


def check_wallet_delete(wallet_id: UUID) -> None:
    if selectors.wallet_has_entries(wallet_id):
        raise WalletHasEntries


def check_wallet_entry_guards(wallet: Wallet, *, currency_id: UUID, opened_on: date) -> None:
    if currency_id != wallet.currency_id:
        raise WalletCurrencyFixed
    if opened_on == wallet.opened_on:
        return
    earliest = selectors.wallet_entry_dates(wallet.pk)
    if earliest is not None and opened_on > earliest:
        raise WalletStartAfterEntries


@transaction.atomic
def update_wallet(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> Wallet:
    wallet = selectors.get_wallet(entry_id, mode=mode)
    if not changes:
        return wallet
    if changes.keys() - set(WALLET_FIELDS):
        raise InvalidWalletValue
    currency = (
        _currency(changes["currency"], mode=mode) if "currency" in changes else wallet.currency
    )
    if "opened_on" in changes:
        raw_opened_on = changes["opened_on"]
        opened_on = (
            wallet.opened_on
            if raw_opened_on == wallet.opened_on
            else check_opened_on(raw_opened_on, now=now)
        )
    else:
        opened_on = wallet.opened_on
    check_wallet_entry_guards(wallet, currency_id=currency.pk, opened_on=opened_on)
    fields = list(changes)
    if "opening_balance" in changes:
        wallet.opening_balance = check_opening_balance(
            changes["opening_balance"], currency=wallet.currency
        )
    if "wallet_type" in changes:
        wallet.wallet_type = _wallet_type(changes["wallet_type"])
    if "opened_on" in changes:
        wallet.opened_on = opened_on
    if "closed" in changes:
        closed = changes["closed"]
        if not isinstance(closed, bool):
            raise InvalidWalletValue
        wallet.closed = closed
    if "note" in changes:
        wallet.note = _wallet_note(changes["note"])
    vault.save_with_stamp(wallet, now=now, fields=fields)
    return selectors.get_wallet(wallet.pk, mode=mode)


def check_category_parent(
    *, flow: str, parent_id: object, category_id: UUID | None = None
) -> Category | None:
    """Resolve and validate a parent against the current tree for local and sync writes."""
    if flow not in CategoryFlow.values or (
        parent_id is not None and not isinstance(parent_id, UUID)
    ):
        raise InvalidCategoryValue
    if parent_id is None:
        return None
    if parent_id == category_id:
        raise InvalidCategoryParent
    parent = selectors.get_category(parent_id)
    if (
        parent.parent_id is not None
        or parent.flow != flow
        or (
            category_id is not None
            and selectors.category_rows().filter(parent_id=category_id).exists()
        )
    ):
        raise InvalidCategoryParent
    return parent


def _category_fields(
    name: object, *, flow: str, parent_id: object, exclude: UUID | None
) -> tuple[str, str, Category | None]:
    if not isinstance(name, str):
        raise InvalidCategoryName
    cleaned = unicodedata.normalize("NFC", name).strip()
    normalized = vault.normalized_if_valid(cleaned, max_length=CATEGORY_NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidCategoryName
    parent = check_category_parent(flow=flow, parent_id=parent_id, category_id=exclude)
    siblings = selectors.category_rows().filter(flow=flow, parent=parent, normalized=normalized)
    if exclude is not None:
        siblings = siblings.exclude(pk=exclude)
    if siblings.exists():
        raise DuplicateCategoryName
    return cleaned, normalized, parent


def check_category_name(
    name: str, *, flow: str, parent_id: UUID | None, exclude: UUID | None = None
) -> str:
    """Check the admin form using the same rules as the write transaction."""
    return _category_fields(name, flow=flow, parent_id=parent_id, exclude=exclude)[0]


@transaction.atomic
def create_category(*, name: str, flow: str, parent_id: UUID | None = None) -> Category:
    cleaned, normalized, parent = _category_fields(
        name, flow=flow, parent_id=parent_id, exclude=None
    )
    category = Category(name=cleaned, normalized=normalized, flow=flow, parent=parent)
    try:
        vault.insert_record(category)
    except IntegrityError:
        raise DuplicateCategoryName from None
    return category


@transaction.atomic
def update_category(category_id: UUID, *, changes: Mapping[str, object]) -> Category:
    category = selectors.get_category(category_id)
    if not changes:
        return category
    if changes.keys() - set(CATEGORY_FIELDS):
        raise InvalidCategoryValue
    category.name, category.normalized, category.parent = _category_fields(
        changes.get('name', category.name), flow=category.flow,
        parent_id=changes.get('parent', category.parent_id), exclude=category.pk,
    )  # fmt: skip
    try:
        vault.save_record(category, fields=["name", "normalized", "parent"])
    except IntegrityError:
        raise DuplicateCategoryName from None
    return category


@transaction.atomic
def delete_category(category_id: UUID) -> None:
    category = selectors.get_category(category_id)
    if selectors.category_rows().filter(parent_id=category_id).exists():
        raise CategoryInUse
    try:
        vault.delete_record(category)
    except ProtectedError:
        raise CategoryHasEntries from None


class _LedgerValues(TypedDict):
    flow: str
    wallet: Wallet
    amount: int
    category: Category | None
    to_wallet: Wallet | None
    to_amount: int | None
    occurred_on: date
    note: str
    not_duplicate: bool


def _ledger_id(value: object) -> UUID:
    if not isinstance(value, UUID):
        raise InvalidLedgerValue
    return value


def _ledger_amount(value: object, *, wallet: Wallet) -> int:
    if not isinstance(value, str):
        raise InvalidLedgerValue
    try:
        amount = parse_amount(value, minor_units=wallet.currency.minor_units)
    except InvalidAmount:
        raise InvalidLedgerAmount from None
    except AmountOutOfRange:
        raise FinanceAmountOutOfRange from None
    if amount <= 0:
        raise InvalidLedgerAmount
    return amount


def _require_open_wallets(*wallets: Wallet | None) -> None:
    if any(wallet is not None and wallet.closed for wallet in wallets):
        raise WalletClosed


_UNCHANGED_AMOUNT = object()


def _checked_entry(
    *,
    mode: PrivacyMode,
    now: datetime,
    values: Mapping[str, object],
    previous: LedgerEntry | None = None,
) -> _LedgerValues:
    wallet = selectors.get_wallet(_ledger_id(values["wallet"]), mode=mode)
    dest_id, category_id = values["to_wallet"], values["category"]
    to_wallet = None if dest_id is None else selectors.get_wallet(_ledger_id(dest_id), mode=mode)
    category = None if category_id is None else selectors.get_category(_ledger_id(category_id))
    _require_open_wallets(wallet, to_wallet)
    if previous is not None:
        _require_open_wallets(previous.wallet, previous.to_wallet)

    flow = values["flow"]
    if not isinstance(flow, str) or flow not in LedgerFlow.values:
        raise InvalidLedgerValue
    transfer = flow == LedgerFlow.TRANSFER
    if (transfer and category is not None) or (
        not transfer and (category is None or category.flow != flow)
    ):
        raise InvalidLedgerCategory
    to_amount_text = values["to_amount"]
    if (transfer and (to_wallet is None or to_wallet.pk == wallet.pk)) or (
        not transfer and (to_wallet is not None or to_amount_text is not None)
    ):
        raise InvalidTransfer

    amount_text = values["amount"]
    if previous is not None and amount_text is _UNCHANGED_AMOUNT:
        if previous.wallet.currency_id != wallet.currency_id:
            raise LedgerAmountNeeded
        amount_text = format_amount(previous.amount, minor_units=wallet.currency.minor_units)

    amount = _ledger_amount(amount_text, wallet=wallet)
    to_amount = None
    if to_wallet is not None:
        same_currency = wallet.currency_id == to_wallet.currency_id
        if previous is not None and to_amount_text is _UNCHANGED_AMOUNT:
            if same_currency:
                to_amount_text = None
            else:
                # The ledger constraint pairs the stored destination amount and wallet.
                old_wallet = cast(Wallet, previous.to_wallet)
                if previous.wallet.currency_id == old_wallet.currency_id:
                    raise TransferAmountNeeded
                if old_wallet.currency_id != to_wallet.currency_id:
                    raise LedgerAmountNeeded
                to_amount_text = format_amount(
                    cast(int, previous.to_amount), minor_units=to_wallet.currency.minor_units
                )
        if to_amount_text is None:
            if not same_currency:
                raise TransferAmountNeeded
            to_amount = amount
        else:
            to_amount = _ledger_amount(to_amount_text, wallet=to_wallet)
        if same_currency and to_amount != amount:
            raise TransferAmountMismatch

    today = timezone.localdate(now)
    occurred_on = values["occurred_on"]
    if occurred_on is None and previous is None:
        occurred_on = today
    if occurred_on is None:
        raise InvalidLedgerDate
    if not isinstance(occurred_on, date) or isinstance(occurred_on, datetime):
        raise InvalidLedgerValue
    if occurred_on > today:
        raise InvalidLedgerDate
    if not FIRST_OPENED_ON <= occurred_on <= LAST_OPENED_ON:
        raise InvalidLedgerDateRange
    if occurred_on < wallet.opened_on or (
        to_wallet is not None and occurred_on < to_wallet.opened_on
    ):
        raise LedgerBeforeWalletStart
    note = values["note"]
    if not isinstance(note, str):
        raise InvalidLedgerValue
    note = unicodedata.normalize("NFC", note).strip()
    if len(note) > NOTE_MAX_LENGTH:
        raise InvalidLedgerNote
    not_duplicate = False if previous is None else values["not_duplicate"]
    if not isinstance(not_duplicate, bool):
        raise InvalidLedgerValue
    if previous is not None and (
        flow != previous.flow
        or wallet.pk != previous.wallet_id
        or amount != previous.amount
        or (to_wallet.pk if to_wallet is not None else None) != previous.to_wallet_id
        or to_amount != previous.to_amount
        or occurred_on != previous.occurred_on
    ):
        not_duplicate = False
    return {
        "flow": flow, "wallet": wallet, "amount": amount, "category": category,
        "to_wallet": to_wallet, "to_amount": to_amount, "occurred_on": occurred_on, "note": note,
        "not_duplicate": not_duplicate,
    }  # fmt: skip


def _merged_entry(entry: LedgerEntry, changes: Mapping[str, object]) -> Mapping[str, object]:
    if changes.keys() - {*LEDGER_FIELDS, "not_duplicate"}:
        raise InvalidLedgerValue
    return {
        "flow": entry.flow, "wallet": entry.wallet_id, "amount": _UNCHANGED_AMOUNT,
        "category": entry.category_id, "to_wallet": entry.to_wallet_id,
        "to_amount": _UNCHANGED_AMOUNT if entry.to_amount is not None else None,
        "occurred_on": entry.occurred_on, "note": entry.note,
        "not_duplicate": entry.not_duplicate,
        **changes,
    }  # fmt: skip


def check_ledger_entry(
    *, mode: PrivacyMode, now: datetime, values: Mapping[str, object], entry_id: UUID | None = None
) -> None:
    """Validate the admin form with the same rules as the write transaction."""
    if entry_id is None:
        _checked_entry(mode=mode, now=now, values=values)
    elif values:
        entry = selectors.get_ledger_entry(entry_id, mode=mode)
        _checked_entry(mode=mode, now=now, values=_merged_entry(entry, values), previous=entry)


@transaction.atomic
def create_ledger_entry(
    *, mode: PrivacyMode, now: datetime, flow: LedgerFlow, wallet_id: UUID, amount: str,
    category_id: UUID | None = None, to_wallet_id: UUID | None = None, to_amount: str | None = None,
    occurred_on: date | None = None, note: str = "",
) -> LedgerEntry:  # fmt: skip
    fields = _checked_entry(mode=mode, now=now, values={
        "flow": flow, "wallet": wallet_id, "amount": amount, "category": category_id,
        "to_wallet": to_wallet_id, "to_amount": to_amount, "occurred_on": occurred_on, "note": note,
    })  # fmt: skip
    entry = LedgerEntry(**fields)
    vault.insert_record(entry)
    return entry


@transaction.atomic
def update_ledger_entry(
    entry_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> LedgerEntry:
    entry = selectors.get_ledger_entry(entry_id, mode=mode)
    if not changes:
        return entry
    fields = _checked_entry(
        mode=mode, now=now, values=_merged_entry(entry, changes), previous=entry
    )
    changed_fields = set(changes)
    if fields["to_amount"] != entry.to_amount:
        changed_fields.add("to_amount")
    if fields["not_duplicate"] != entry.not_duplicate:
        changed_fields.add("not_duplicate")
    for key, value in fields.items():
        if key in changed_fields:
            setattr(entry, key, value)
    vault.save_record(entry, fields=changed_fields)
    return entry


@transaction.atomic
def mark_not_duplicates(entry_ids: Sequence[UUID], *, mode: PrivacyMode) -> list[LedgerEntry]:
    unique_ids = list(dict.fromkeys(entry_ids))
    entries = [selectors.get_ledger_entry(entry_id, mode=mode) for entry_id in unique_ids]
    for entry in entries:
        if not entry.not_duplicate:
            entry.not_duplicate = True
            vault.save_record(
                entry,
                fields=("not_duplicate",),
                rev=next_rev(entry.rev, "not_duplicate"),
            )
    return entries


def check_ledger_delete(entry: LedgerEntry) -> None:
    _require_open_wallets(entry.wallet, entry.to_wallet)


@transaction.atomic
def delete_ledger_entry(entry_id: UUID, *, mode: PrivacyMode) -> None:
    """Delete a ledger entry and bump each matching row so different deletes clash on sync.

    A conflict too many is accepted here; a lost transaction is not.
    """
    entry = selectors.get_ledger_entry(entry_id, mode=mode)
    check_ledger_delete(entry)
    partners = duplicates.direct_duplicates(entry, mode=mode)
    vault.delete_record(entry)
    change = f"kept_duplicate:{entry_id}"
    for row in partners:
        vault.save_record(row, fields=(), rev=next_rev(row.rev, change))


@transaction.atomic
def create_wallet_check(
    wallet_id: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    balance: str,
    checked_on: date | None = None,
) -> WalletCheck:
    wallet = selectors.get_wallet(wallet_id, mode=mode)
    today = timezone.localdate(now)
    day = today if checked_on is None else checked_on
    if not isinstance(day, date) or isinstance(day, datetime):
        raise InvalidCheckDate
    if day > today or day > LAST_OPENED_ON:
        raise InvalidCheckDate
    if day < wallet.opened_on:
        raise CheckBeforeWalletStart
    amount = check_opening_balance(balance, currency=wallet.currency)
    check = WalletCheck(wallet=wallet, checked_on=day, balance=amount)
    vault.insert_record(check)
    return check


@transaction.atomic
def delete_wallet_check(
    check_id: UUID, *, mode: PrivacyMode, wallet_id: UUID | None = None
) -> None:
    check = selectors.get_wallet_check(check_id, mode=mode, wallet_id=wallet_id)
    vault.delete_record(check)
