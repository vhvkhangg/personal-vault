"""Wallet rows for the markdown exporter."""

from collections.abc import Iterator

from apps.finance import selectors
from apps.finance.models import WalletType
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.money import format_amount
from shared.privacy import PrivacyMode

COLUMNS = (
    'Tên', 'Tên khác', 'Loại', 'Tiền tệ', 'Số dư đầu', 'Ngày bắt đầu', 'Đã đóng', 'Tag',
    'Yêu thích', 'Ghi chú',
)  # fmt: skip


def wallet_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    wallets = selectors.list_wallets(mode=mode)
    selected = selectors.wallet_rows(mode=mode).filter(pk__in=[wallet.pk for wallet in wallets])
    other_names = vault.other_names_by_entry(selected, mode=mode)
    tags = vault.tags_by_entry(selected, mode=mode)
    labels = dict(WalletType.choices)
    for wallet in wallets:
        currency = wallet.currency
        amount = format_amount(wallet.opening_balance, minor_units=currency.minor_units)
        yield ExportRow(
            cells=(
                getattr(wallet, vault.PRIMARY_NAME, "") or "",
                "; ".join(other_names.get(wallet.pk, [])),
                labels.get(wallet.wallet_type, wallet.wallet_type),
                currency.code,
                f"{amount} {currency.code}",
                wallet.opened_on.isoformat(),
                "Có" if wallet.closed else "",
                ", ".join(tags.get(wallet.pk, [])),
                "★" if wallet.favorite else "",
                wallet.note,
            ),
            private=True,
        )


EXPORTER = Exporter(module="wallets", title="Ví", columns=COLUMNS, rows=wallet_rows)
