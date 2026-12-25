"""Finance rows for the markdown exporter."""

from collections.abc import Iterator

from django.db import transaction

from apps.finance import checks, selectors
from apps.finance.checks import CheckResult, CheckState
from apps.finance.displays import category_path, ledger_rate
from apps.finance.models import WalletType
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.money import format_amount
from shared.privacy import PrivacyMode

COLUMNS = (
    'Tên', 'Tên khác', 'Loại', 'Tiền tệ', 'Số dư đầu', 'Số dư', 'Đối chiếu gần nhất',
    'Ngày bắt đầu', 'Đã đóng', 'Tag', 'Yêu thích', 'Ghi chú',
)  # fmt: skip


def _latest_check_text(result: CheckResult | None, *, minor_units: int, code: str) -> str:
    if result is None:
        return ""
    day = result.check.checked_on.isoformat()
    if result.state is CheckState.MATCHED:
        return f"Khớp {day}"
    if result.difference is None:
        return ""
    diff = format_amount(result.difference, minor_units=minor_units)
    return f"Lệch {diff} {code} {day}"


def wallet_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    with transaction.atomic():
        wallets = selectors.list_wallets(mode=mode)
        wallet_ids = [wallet.pk for wallet in wallets]
        selected = selectors.wallet_rows(mode=mode).filter(pk__in=wallet_ids)
        other_names = vault.other_names_by_entry(selected, mode=mode)
        tags = vault.tags_by_entry(selected, mode=mode)
        latest = checks.latest_results(wallet_ids, mode=mode)
    labels = dict(WalletType.choices)
    for wallet in wallets:
        currency = wallet.currency
        amount = format_amount(wallet.opening_balance, minor_units=currency.minor_units)
        balance = format_amount(wallet.balance, minor_units=currency.minor_units)
        yield ExportRow(
            cells=(
                getattr(wallet, vault.PRIMARY_NAME, "") or "",
                "; ".join(other_names.get(wallet.pk, [])),
                labels.get(wallet.wallet_type, wallet.wallet_type),
                currency.code,
                f"{amount} {currency.code}",
                f"{balance} {currency.code}",
                _latest_check_text(
                    latest.get(wallet.pk), minor_units=currency.minor_units, code=currency.code
                ),
                wallet.opened_on.isoformat(),
                "Có" if wallet.closed else "",
                ", ".join(tags.get(wallet.pk, [])),
                "★" if wallet.favorite else "",
                wallet.note,
            ),
        )


EXPORTER = Exporter(module="wallets", title="Ví", columns=COLUMNS, rows=wallet_rows)


LEDGER_COLUMNS = (
    "Ngày", "Loại", "Ví", "Danh mục", "Số tiền", "Đến ví", "Số tiền nhận", "Tỷ giá", "Ghi chú",
)  # fmt: skip


def ledger_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    rows = selectors.with_ledger_wallet_names(selectors.list_ledger_entries(mode=mode), mode=mode)
    for entry in rows:
        currency = entry.wallet.currency
        amount = format_amount(entry.amount, minor_units=currency.minor_units)
        received = ""
        if entry.to_wallet is not None and entry.to_amount is not None:
            destination = entry.to_wallet.currency
            value = format_amount(entry.to_amount, minor_units=destination.minor_units)
            received = f"{value} {destination.code}"
        yield ExportRow(
            cells=(
                entry.occurred_on.isoformat(),
                entry.get_flow_display(),
                entry.wallet_name or "",
                category_path(entry.category) if entry.category is not None else "",
                f"{amount} {currency.code}",
                entry.to_wallet_name or "",
                received,
                ledger_rate(entry),
                entry.note,
            ),
        )


LEDGER_EXPORTER = Exporter(
    module="ledger", title="Giao dịch", columns=LEDGER_COLUMNS, rows=ledger_rows, sort_key=None
)
