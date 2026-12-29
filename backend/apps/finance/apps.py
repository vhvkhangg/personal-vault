from django.apps import AppConfig

from shared.privacy import PrivacyMode


def _no_sync_notes(*, mode: PrivacyMode) -> list[str]:
    del mode
    return []


class FinanceConfig(AppConfig):
    name = "apps.finance"
    label = "finance"  # permanent (ADR-0001)
    verbose_name = "Tài chính"

    def ready(self) -> None:
        from apps.finance.exports import EXPORTER, LEDGER_EXPORTER
        from apps.finance.models import BankMail, Category, LedgerEntry, Recurring, Wallet
        from apps.finance.search_sources import wallet_text
        from apps.finance.services import check_wallet_delete, read_after_sync
        from apps.finance.sync_checks import (
            bank_mail_names,
            check_edited_bank_mail,
            check_edited_category,
            check_edited_ledger_entry,
            check_edited_recurring,
            check_edited_wallet,
            check_received_category,
            check_received_wallet,
            check_received_wallet_delete,
            ledger_entry_names,
        )
        from apps.portability.exporters import register as register_export
        from apps.sync.hooks import (
            register as register_hook,
        )
        from apps.sync.hooks import (
            register_amounts,
            register_names,
            register_together,
        )
        from apps.vault.delete_guards import register as register_delete_guard
        from apps.vault.kinds import register as register_kind
        from apps.vault.record_checks import register as register_check
        from apps.vault.record_checks import register_delete as register_delete_check
        from apps.vault.record_checks import register_edit
        from apps.vault.search_sources import register as register_source

        register_kind(Wallet.entry_kind())
        register_source(Wallet.entry_kind(), wallet_text)
        register_export(EXPORTER)
        register_export(LEDGER_EXPORTER)
        register_check(Category, check_received_category)
        register_check(Wallet, check_received_wallet)
        register_delete_check(Wallet, check_received_wallet_delete)
        register_edit(Category, check_edited_category)
        register_edit(Wallet, check_edited_wallet)
        register_edit(LedgerEntry, check_edited_ledger_entry)
        register_edit(BankMail, check_edited_bank_mail)
        register_edit(Recurring, check_edited_recurring)
        register_together(
            (
                "finance.wallet.currency_id",
                "finance.wallet.opening_balance",
                "finance.wallet.opened_on",
            ),
            (
                "finance.ledgerentry.flow",
                "finance.ledgerentry.wallet_id",
                "finance.ledgerentry.amount",
                "finance.ledgerentry.category_id",
                "finance.ledgerentry.to_wallet_id",
                "finance.ledgerentry.to_amount",
                "finance.ledgerentry.not_duplicate",
                "finance.ledgerentry.mail_id",
                "finance.ledgerentry.remember",
            ),
            (
                "finance.bankmail.kind",
                "finance.bankmail.mailbox",
                "finance.bankmail.sent_at",
                "finance.bankmail.occurred_at",
                "finance.bankmail.amount_text",
                "finance.bankmail.currency_code",
                "finance.bankmail.payee",
                "finance.bankmail.content",
                "finance.bankmail.reference",
                "finance.bankmail.tail",
                "finance.bankmail.paid_from",
                "finance.bankmail.subject",
                "finance.bankmail.problem",
                "finance.bankmail.state",
                "finance.bankmail.round",
            ),
            (
                "finance.budget.amount",
                "finance.budget.month_amount",
            ),
            (
                "finance.recurring.flow",
                "finance.recurring.wallet_id",
                "finance.recurring.amount",
                "finance.recurring.category_id",
                "finance.recurring.to_wallet_id",
            ),
            (
                "finance.recurring.unit",
                "finance.recurring.every",
                "finance.recurring.first_on",
                "finance.recurring.last_on",
                "finance.recurring.remind_from",
            ),
            (
                "finance.recurringturn.state",
                "finance.recurringturn.entry_id",
            ),
        )
        register_delete_guard(Wallet.entry_kind(), check_wallet_delete)
        register_amounts(
            {
                ("finance.ledgerentry", "amount"): ("wallet", "currency"),
                ("finance.ledgerentry", "to_amount"): ("to_wallet", "currency"),
                ("finance.wallet", "opening_balance"): ("currency",),
                ("finance.walletcheck", "balance"): ("wallet", "currency"),
                ("finance.budget", "amount"): ("currency",),
                ("finance.budget", "month_amount"): ("currency",),
                ("finance.recurring", "amount"): ("wallet", "currency"),
            }
        )
        register_names("finance.ledgerentry", ledger_entry_names)
        register_names("finance.bankmail", bank_mail_names)
        register_hook("bank_mail", after_sync=read_after_sync, notes=_no_sync_notes)
