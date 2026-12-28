"""Repeat and recurring-turn writes for finance."""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from datetime import date, datetime
from typing import TypedDict, cast
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.finance import recurring as recurring_reads
from apps.finance import schedule, selectors
from apps.finance.models import (
    FIRST_OPENED_ON,
    LAST_OPENED_ON,
    RECURRING_DATE_RANGE_MESSAGE,
    RECURRING_EVERY_MAX,
    RECURRING_EVERY_MESSAGE,
    RECURRING_EVERY_MIN,
    RECURRING_LAST_BEFORE_FIRST_MESSAGE,
    RECURRING_NAME_MAX_LENGTH,
    RECURRING_NAME_MESSAGE,
    RECURRING_SAME_CURRENCY_MESSAGE,
    RECURRING_TRANSFER_MESSAGE,
    Category,
    LedgerFlow,
    LedgerSource,
    Recurring,
    RecurringTurn,
    RepeatUnit,
    TurnState,
    Wallet,
)
from apps.finance.services.ledger import (
    LEDGER_FIELDS,
    InvalidLedgerAmount,
    InvalidLedgerCategory,
    InvalidLedgerValue,
    LedgerAmountNeeded,
    WalletClosed,
    create_entry_from,
)
from apps.finance.services.wallets import FinanceAmountOutOfRange
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.money import AmountOutOfRange, InvalidAmount, format_amount, parse_amount
from shared.privacy import PrivacyMode

RECURRING_FIELDS = (
    "name",
    "flow",
    "wallet",
    "amount",
    "category",
    "to_wallet",
    "unit",
    "every",
    "first_on",
    "last_on",
)


class InvalidRecurringValue(vault_reads.VaultError):
    public_message = "Thông tin khoản lặp lại không hợp lệ."


class InvalidRecurringName(vault_reads.VaultError):
    public_message = RECURRING_NAME_MESSAGE


class InvalidRecurringEvery(vault_reads.VaultError):
    public_message = RECURRING_EVERY_MESSAGE


class InvalidRecurringDateRange(vault_reads.VaultError):
    public_message = RECURRING_DATE_RANGE_MESSAGE


class RecurringLastBeforeFirst(vault_reads.VaultError):
    public_message = RECURRING_LAST_BEFORE_FIRST_MESSAGE


class InvalidRecurringTransfer(vault_reads.VaultError):
    public_message = RECURRING_TRANSFER_MESSAGE


class RecurringTransferCurrency(vault_reads.VaultError):
    public_message = RECURRING_SAME_CURRENCY_MESSAGE


class RecurringWalletClosed(vault_reads.VaultError):
    public_message = "Ví đã đóng: sửa khoản lặp lại để chọn ví khác, hoặc xóa khoản đó."


class TurnChangedMeanwhile(vault_reads.VaultError):
    public_message = (
        "Khoản này đã thay đổi hoặc được xử lý ở nơi khác (đồng bộ hoặc tab khác) "
        "nên chưa ghi gì. Đây là danh sách mới nhất."
    )


class SuggestedEntryChanged(vault_reads.VaultError):
    public_message = "Giao dịch đó đã thay đổi hoặc bị xóa nên chưa gắn. Xem lại danh sách mới."


class _RecurringValues(TypedDict):
    name: str
    flow: str
    wallet: Wallet
    amount: int | None
    category: Category | None
    to_wallet: Wallet | None
    unit: str
    every: int
    first_on: date
    last_on: date | None
    remind_from: date


_UNCHANGED_AMOUNT = object()


def _uuid(value: object) -> UUID:
    if not isinstance(value, UUID):
        raise InvalidRecurringValue
    return value


def _optional_amount(value: object, *, wallet: Wallet) -> int | None:
    if value is None:
        return None
    if not isinstance(value, str):
        raise InvalidRecurringValue
    cleaned = value.strip()
    if not cleaned:
        return None
    try:
        parsed = parse_amount(cleaned, minor_units=wallet.currency.minor_units)
    except InvalidAmount:
        raise InvalidLedgerAmount from None
    except AmountOutOfRange:
        raise FinanceAmountOutOfRange from None
    if parsed <= 0:
        raise InvalidLedgerAmount
    return parsed


def _checked_recurring(
    *,
    mode: PrivacyMode,
    now: datetime,
    values: Mapping[str, object],
    previous: Recurring | None = None,
) -> _RecurringValues:
    raw_name = values["name"]
    if not isinstance(raw_name, str):
        raise InvalidRecurringName
    name = unicodedata.normalize("NFC", raw_name).strip()
    if vault.normalized_if_valid(name, max_length=RECURRING_NAME_MAX_LENGTH) is None:
        raise InvalidRecurringName

    wallet = selectors.get_wallet(_uuid(values["wallet"]), mode=mode)
    dest_id, cat_id = values["to_wallet"], values["category"]
    to_wallet = None if dest_id is None else selectors.get_wallet(_uuid(dest_id), mode=mode)
    category = None if cat_id is None else selectors.get_category(_uuid(cat_id))

    if previous is None:
        if wallet.closed or (to_wallet is not None and to_wallet.closed):
            raise WalletClosed
    else:
        if (wallet.pk != previous.wallet_id and wallet.closed) or (
            to_wallet is not None and to_wallet.pk != previous.to_wallet_id and to_wallet.closed
        ):
            raise WalletClosed

    flow = values["flow"]
    if not isinstance(flow, str) or flow not in LedgerFlow.values:
        raise InvalidRecurringValue
    transfer = flow == LedgerFlow.TRANSFER
    if (transfer and category is not None) or (
        not transfer and (category is None or category.flow != flow)
    ):
        raise InvalidLedgerCategory
    if (transfer and (to_wallet is None or to_wallet.pk == wallet.pk)) or (
        not transfer and to_wallet is not None
    ):
        raise InvalidRecurringTransfer
    if transfer and to_wallet is not None and wallet.currency_id != to_wallet.currency_id:
        raise RecurringTransferCurrency

    amount_text = values["amount"]
    if previous is not None and amount_text is _UNCHANGED_AMOUNT:
        if previous.amount is None:
            amount_text = None
        elif previous.wallet.currency_id != wallet.currency_id:
            raise LedgerAmountNeeded
        else:
            amount_text = format_amount(previous.amount, minor_units=wallet.currency.minor_units)
    amount = _optional_amount(amount_text, wallet=wallet)

    unit = values["unit"]
    if not isinstance(unit, str) or unit not in RepeatUnit.values:
        raise InvalidRecurringValue

    every = values["every"]
    if (
        isinstance(every, bool)
        or not isinstance(every, int)
        or not RECURRING_EVERY_MIN <= every <= RECURRING_EVERY_MAX
    ):
        raise InvalidRecurringEvery

    first_on = values["first_on"]
    if not isinstance(first_on, date) or isinstance(first_on, datetime):
        raise InvalidRecurringValue
    if not FIRST_OPENED_ON <= first_on <= LAST_OPENED_ON:
        raise InvalidRecurringDateRange

    last_on = values["last_on"]
    if last_on is not None:
        if not isinstance(last_on, date) or isinstance(last_on, datetime):
            raise InvalidRecurringValue
        if not FIRST_OPENED_ON <= last_on <= LAST_OPENED_ON:
            raise InvalidRecurringDateRange
        if last_on < first_on:
            raise RecurringLastBeforeFirst

    today = timezone.localdate(now)
    if (
        previous is None
        or unit != previous.unit
        or every != previous.every
        or first_on != previous.first_on
    ):
        remind_from = today
    else:
        remind_from = previous.remind_from

    return {
        "name": name,
        "flow": flow,
        "wallet": wallet,
        "amount": amount,
        "category": category,
        "to_wallet": to_wallet,
        "unit": unit,
        "every": every,
        "first_on": first_on,
        "last_on": last_on,
        "remind_from": remind_from,
    }


def _merged_recurring(repeat: Recurring, changes: Mapping[str, object]) -> Mapping[str, object]:
    if changes.keys() - set(RECURRING_FIELDS):
        raise InvalidRecurringValue
    return {
        "name": repeat.name,
        "flow": repeat.flow,
        "wallet": repeat.wallet_id,
        "amount": _UNCHANGED_AMOUNT,
        "category": repeat.category_id,
        "to_wallet": repeat.to_wallet_id,
        "unit": repeat.unit,
        "every": repeat.every,
        "first_on": repeat.first_on,
        "last_on": repeat.last_on,
        **changes,
    }


def check_recurring(
    *,
    mode: PrivacyMode,
    now: datetime,
    values: Mapping[str, object],
    recurring_id: UUID | None = None,
) -> None:
    """Validate the admin form and mixed sync conflicts with the service's own rules."""
    if recurring_id is None:
        _checked_recurring(mode=mode, now=now, values=values)
    elif values:
        repeat = recurring_reads.get_recurring(recurring_id, mode=mode)
        _checked_recurring(
            mode=mode, now=now, values=_merged_recurring(repeat, values), previous=repeat
        )


@transaction.atomic
def create_recurring(
    *,
    mode: PrivacyMode,
    now: datetime,
    name: str,
    flow: LedgerFlow,
    wallet_id: UUID,
    first_on: date,
    amount: str | None = None,
    category_id: UUID | None = None,
    to_wallet_id: UUID | None = None,
    unit: RepeatUnit = RepeatUnit.MONTH,
    every: int = 1,
    last_on: date | None = None,
) -> Recurring:
    fields = _checked_recurring(
        mode=mode,
        now=now,
        values={
            "name": name,
            "flow": flow,
            "wallet": wallet_id,
            "amount": amount,
            "category": category_id,
            "to_wallet": to_wallet_id,
            "unit": unit,
            "every": every,
            "first_on": first_on,
            "last_on": last_on,
        },
    )
    repeat = Recurring(**fields)
    vault.insert_record(repeat)
    return repeat


@transaction.atomic
def update_recurring(
    recurring_id: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    changes: Mapping[str, object],
) -> Recurring:
    repeat = recurring_reads.get_recurring(recurring_id, mode=mode)
    if not changes:
        return repeat
    fields = _checked_recurring(
        mode=mode, now=now, values=_merged_recurring(repeat, changes), previous=repeat
    )
    changed_fields: list[str] = []
    for key, value in fields.items():
        current = getattr(repeat, key)
        if current != value:
            setattr(repeat, key, value)
            changed_fields.append(key)
    if not changed_fields:
        return repeat
    vault.save_record(repeat, fields=changed_fields)
    return repeat


@transaction.atomic
def delete_recurring(recurring_id: UUID, *, mode: PrivacyMode) -> None:
    repeat = recurring_reads.get_recurring(recurring_id, mode=mode)
    vault.delete_record(repeat)


def _require_waiting_turn(
    repeat: Recurring, due_on: date, *, mode: PrivacyMode, today: date
) -> RecurringTurn | None:
    if (
        not isinstance(due_on, date)
        or isinstance(due_on, datetime)
        or not FIRST_OPENED_ON <= due_on <= LAST_OPENED_ON
        or due_on > today
    ):
        raise TurnChangedMeanwhile
    all_turns = list(selectors.recurring_turn_rows(mode=mode))
    displaced = recurring_reads.displaced_turn_ids(all_turns)
    turn = next(
        (row for row in all_turns if row.recurring_id == repeat.pk and row.due_on == due_on),
        None,
    )
    if recurring_reads.is_turn_settled(turn, displaced=displaced):
        raise TurnChangedMeanwhile
    if turn is None:
        end = min(due_on, repeat.last_on) if repeat.last_on is not None else due_on
        scheduled = schedule.due_days(
            repeat.first_on,
            repeat.unit,
            repeat.every,
            start=max(due_on, repeat.remind_from),
            end=end,
        )
        if scheduled != [due_on]:
            raise TurnChangedMeanwhile
    return turn


def _save_turn(
    repeat: Recurring,
    due_on: date,
    existing: RecurringTurn | None,
    *,
    state: TurnState,
    entry_id: UUID | None,
) -> RecurringTurn:
    if existing is None:
        tid = recurring_reads.turn_id(repeat.pk, due_on)
        turn = RecurringTurn(
            id=tid,
            recurring=repeat,
            due_on=due_on,
            state=state,
            entry_id=entry_id,
        )
        vault.insert_record(turn, rev=recurring_reads.turn_rev(tid, state=state, entry_id=entry_id))
        return turn
    existing.state = state
    existing.entry_id = entry_id
    vault.save_record(
        existing,
        fields=("state", "entry"),
        rev=recurring_reads.turn_rev(existing.rev, state=state, entry_id=entry_id),
    )
    return existing


def _require_expected_state(
    repeat_id: UUID, due_on: date, *, expected_state: str, mode: PrivacyMode, today: date
) -> None:
    current = recurring_reads.waiting_row_state(repeat_id, due_on, mode=mode, today=today)
    if current is None or current != expected_state:
        raise TurnChangedMeanwhile


@transaction.atomic
def record_turn(
    recurring_id: UUID,
    due_on: date,
    *,
    mode: PrivacyMode,
    now: datetime,
    values: Mapping[str, object] | None = None,
    expected_state: str | None = None,
) -> RecurringTurn:
    repeat = recurring_reads.get_recurring(recurring_id, mode=mode)
    today = timezone.localdate(now)
    if expected_state is not None:
        _require_expected_state(
            repeat.pk, due_on, expected_state=expected_state, mode=mode, today=today
        )
    turn = _require_waiting_turn(repeat, due_on, mode=mode, today=today)

    merged: dict[str, object] = {
        "flow": LedgerFlow(repeat.flow),
        "wallet": repeat.wallet_id,
        "amount": (
            format_amount(repeat.amount, minor_units=repeat.wallet.currency.minor_units)
            if repeat.amount is not None
            else ""
        ),
        "category": repeat.category_id,
        "to_wallet": repeat.to_wallet_id,
        "to_amount": None,
        "occurred_on": due_on,
        "note": repeat.name,
    }
    amount_given = values is not None and "amount" in values
    if values is not None:
        if values.keys() - set(LEDGER_FIELDS):
            raise InvalidLedgerValue
        merged.update(values)

    wallet_id = merged["wallet"]
    to_wallet_id = merged["to_wallet"]
    if not isinstance(wallet_id, UUID):
        raise InvalidLedgerValue
    if (wallet_id == repeat.wallet_id and repeat.wallet.closed) or (
        to_wallet_id is not None
        and to_wallet_id == repeat.to_wallet_id
        and repeat.to_wallet is not None
        and repeat.to_wallet.closed
    ):
        raise RecurringWalletClosed
    if not amount_given and repeat.amount is not None and wallet_id != repeat.wallet_id:
        target_wallet = selectors.get_wallet(wallet_id, mode=mode)
        if target_wallet.closed:
            raise WalletClosed
        if target_wallet.currency_id != repeat.wallet.currency_id:
            raise LedgerAmountNeeded

    raw_amount = merged["amount"]
    if raw_amount is None or (isinstance(raw_amount, str) and not raw_amount.strip()):
        raise InvalidLedgerAmount

    flow_val = merged["flow"]
    if not isinstance(flow_val, str) or flow_val not in LedgerFlow.values:
        raise InvalidLedgerValue
    if not isinstance(raw_amount, str):
        raise InvalidLedgerValue

    entry = create_entry_from(
        mode=mode,
        now=now,
        flow=LedgerFlow(flow_val),
        wallet_id=wallet_id,
        amount=raw_amount,
        category_id=cast(UUID | None, merged["category"]),
        to_wallet_id=cast(UUID | None, to_wallet_id),
        to_amount=cast(str | None, merged["to_amount"]),
        occurred_on=cast(date | None, merged["occurred_on"]),
        note=cast(str, merged["note"]),
        source=LedgerSource.REPEAT,
    )
    saved = _save_turn(repeat, due_on, turn, state=TurnState.RECORDED, entry_id=entry.pk)
    saved.entry = entry
    return saved


@transaction.atomic
def skip_turn(
    recurring_id: UUID,
    due_on: date,
    *,
    mode: PrivacyMode,
    now: datetime,
    expected_state: str | None = None,
) -> RecurringTurn:
    repeat = recurring_reads.get_recurring(recurring_id, mode=mode)
    today = timezone.localdate(now)
    if expected_state is not None:
        _require_expected_state(
            repeat.pk, due_on, expected_state=expected_state, mode=mode, today=today
        )
    turn = _require_waiting_turn(repeat, due_on, mode=mode, today=today)
    return _save_turn(repeat, due_on, turn, state=TurnState.SKIPPED, entry_id=None)


@transaction.atomic
def take_turn(
    recurring_id: UUID,
    due_on: date,
    *,
    entry_id: UUID,
    mode: PrivacyMode,
    now: datetime,
    expected_state: str | None = None,
) -> RecurringTurn:
    repeat = recurring_reads.get_recurring(recurring_id, mode=mode)
    today = timezone.localdate(now)
    turn = _require_waiting_turn(repeat, due_on, mode=mode, today=today)
    row = recurring_reads.review_row_for(repeat.pk, due_on, mode=mode, today=today)
    if row is None:
        raise TurnChangedMeanwhile
    if expected_state is not None:
        posted = recurring_reads.split_row_state(expected_state)
        current = recurring_reads.split_row_state(row.state)
        if posted is None or current is None or posted[0] != current[0]:
            raise TurnChangedMeanwhile
        if posted[1] != current[1]:
            raise SuggestedEntryChanged
    if not isinstance(entry_id, UUID) or row.look_alike is None or entry_id != row.look_alike.pk:
        raise SuggestedEntryChanged

    saved = _save_turn(repeat, due_on, turn, state=TurnState.RECORDED, entry_id=row.look_alike.pk)
    saved.entry = row.look_alike
    return saved


@transaction.atomic
def reopen_turn(
    recurring_id: UUID,
    due_on: date,
    *,
    mode: PrivacyMode,
    now: datetime,
    expected_state: str | None = None,
) -> RecurringTurn:
    repeat = recurring_reads.get_recurring(recurring_id, mode=mode)
    today = timezone.localdate(now)
    if (
        not isinstance(due_on, date)
        or isinstance(due_on, datetime)
        or not FIRST_OPENED_ON <= due_on <= LAST_OPENED_ON
        or due_on > today
    ):
        raise TurnChangedMeanwhile
    all_turns = list(selectors.recurring_turn_rows(mode=mode))
    displaced = recurring_reads.displaced_turn_ids(all_turns)
    turn = next(
        (row for row in all_turns if row.recurring_id == repeat.pk and row.due_on == due_on),
        None,
    )
    if turn is None or not recurring_reads.is_turn_settled(turn, displaced=displaced):
        raise TurnChangedMeanwhile
    if expected_state is not None:
        current = recurring_reads.row_state(repeat, due_on, turn=turn, look_alike=None)
        if expected_state != current:
            raise TurnChangedMeanwhile
    return _save_turn(repeat, due_on, turn, state=TurnState.OPEN, entry_id=None)
