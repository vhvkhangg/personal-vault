from django.apps import AppConfig


class FinanceConfig(AppConfig):
    name = "apps.finance"
    label = "finance"  # permanent (ADR-0001)
    verbose_name = "Tài chính"

    def ready(self) -> None:
        from apps.finance.exports import EXPORTER, LEDGER_EXPORTER
        from apps.finance.models import Category, Wallet
        from apps.finance.search_sources import wallet_text
        from apps.finance.services import check_wallet_delete
        from apps.finance.sync_checks import (
            check_received_category,
            check_received_wallet,
            check_received_wallet_delete,
        )
        from apps.portability.exporters import register as register_export
        from apps.sync.hooks import register_amounts
        from apps.vault.delete_guards import register as register_delete_guard
        from apps.vault.kinds import register as register_kind
        from apps.vault.record_checks import register as register_check
        from apps.vault.record_checks import register_delete as register_delete_check
        from apps.vault.search_sources import register as register_source

        register_kind(Wallet.entry_kind())
        register_source(Wallet.entry_kind(), wallet_text)
        register_export(EXPORTER)
        register_export(LEDGER_EXPORTER)
        register_check(Category, check_received_category)
        register_check(Wallet, check_received_wallet)
        register_delete_check(Wallet, check_received_wallet_delete)
        register_delete_guard(Wallet.entry_kind(), check_wallet_delete)
        register_amounts(
            {
                ("finance.ledgerentry", "amount"): ("wallet", "currency"),
                ("finance.ledgerentry", "to_amount"): ("to_wallet", "currency"),
                ("finance.wallet", "opening_balance"): ("currency",),
            }
        )
