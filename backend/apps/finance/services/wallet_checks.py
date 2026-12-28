"""Wallet balance check writes for finance."""

from datetime import date, datetime
from uuid import UUID

from django.db import transaction
from django.utils import timezone

from apps.finance import selectors
from apps.finance.models import LAST_OPENED_ON, WalletCheck
from apps.finance.services.wallets import check_opening_balance
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from shared.privacy import PrivacyMode


class InvalidCheckDate(vault_reads.VaultError):
    public_message = "Ngày đối chiếu không được sau hôm nay."


class CheckBeforeWalletStart(vault_reads.VaultError):
    public_message = (
        "Ngày đối chiếu không được trước ngày bắt đầu của ví. "
        "Chọn ngày sau, hoặc sửa ngày bắt đầu của ví."
    )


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
