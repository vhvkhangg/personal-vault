"""Reads for wallets, categories and ledger entries. Finance is never NSFW: wallets and the
ledger still go through the vault's filter, and a read that touches neither takes no mode."""

from collections import defaultdict
from collections.abc import Collection, Sequence
from datetime import date
from itertools import batched
from typing import cast
from uuid import UUID

from django.db.models import BigIntegerField, Case, F, OuterRef, Q, QuerySet, Subquery, Sum, When
from django.db.models.functions import Coalesce

from apps.finance.models import (
    DEFAULT_CURRENCY_CODE,
    BankMail,
    Budget,
    Category,
    CategoryFlow,
    LedgerEntry,
    LedgerFlow,
    LedgerSource,
    MailReading,
    MailState,
    Recurring,
    RecurringTurn,
    TurnState,
    Wallet,
    WalletCheck,
    WalletType,
)
from apps.vault import selectors as vault
from apps.vault.models import Currency
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

_WALLET_TYPE_ORDER = {kind: order for order, kind in enumerate(WalletType.values)}


class CategoryNotFound(vault.NotFoundError):
    """No category with this id."""


class LedgerEntryNotFound(vault.NotFoundError):
    """No transaction this mode can see with this id."""


class WalletCheckNotFound(vault.NotFoundError):
    """No wallet check this mode can see with this id."""


def wallet_rows(*, mode: PrivacyMode, tag_ids: Sequence[UUID] = ()) -> QuerySet[Wallet]:
    rows = vault.entry_rows(Wallet.objects.select_related("currency"), mode=mode, tag_ids=tag_ids)
    entries = ledger_rows(mode=mode)
    return rows.annotate(
        **{
            "balance": F("opening_balance")
            + ledger_sum(entries, LedgerFlow.INCOME, wallet_field="wallet", amount_field="amount")
            - ledger_sum(entries, LedgerFlow.EXPENSE, wallet_field="wallet", amount_field="amount")
            - ledger_sum(entries, LedgerFlow.TRANSFER, wallet_field="wallet", amount_field="amount")
            + ledger_sum(
                entries, LedgerFlow.TRANSFER, wallet_field="to_wallet", amount_field="to_amount"
            )
        }
    )


def ordered_wallet_admin_rows(*, mode: PrivacyMode) -> QuerySet[Wallet]:
    rank = Case(
        *(When(wallet_type=kind, then=position) for kind, position in _WALLET_TYPE_ORDER.items()),
        default=len(_WALLET_TYPE_ORDER),
    )
    return wallet_rows(mode=mode).order_by("closed", rank, "pk")


def wallet_sort_key(
    wallet_type: str, *, closed: bool, name: str
) -> tuple[bool, int, tuple[object, ...]]:
    return (
        closed,
        _WALLET_TYPE_ORDER.get(wallet_type, len(_WALLET_TYPE_ORDER)),
        vietnamese_sort_key(name),
    )


def list_wallets(
    *, mode: PrivacyMode, wallet_type: WalletType | None = None, currency_id: UUID | None = None,
    closed: bool | None = None, tag_ids: Sequence[UUID] = (),
) -> list[Wallet]:  # fmt: skip
    rows = wallet_rows(mode=mode, tag_ids=tag_ids)
    if wallet_type is not None:
        rows = rows.filter(wallet_type=wallet_type)
    if currency_id is not None:
        rows = rows.filter(currency_id=currency_id)
    if closed is not None:
        rows = rows.filter(closed=closed)
    return sorted(
        rows.order_by("pk"),
        key=lambda wallet: wallet_sort_key(
            wallet.wallet_type, closed=wallet.closed, name=getattr(wallet, vault.PRIMARY_NAME) or ""
        ),
    )


def get_wallet(entry_id: UUID, *, mode: PrivacyMode) -> Wallet:
    wallet = wallet_rows(mode=mode).filter(pk=entry_id).first()
    if wallet is None:
        raise vault.EntryNotFound
    return wallet


def with_wallet_details(wallet: Wallet, *, mode: PrivacyMode) -> Wallet:
    wallet.pv_wallet_names = list(vault.list_names(wallet.pk, mode=mode))
    wallet.pv_wallet_tags = vault.list_entry_tags(wallet.pk, mode=mode)
    return wallet


def currency_options(*, mode: PrivacyMode) -> QuerySet[Currency]:
    visible = vault.list_reference(vault.ReferenceList.CURRENCY, mode=mode)
    return Currency.objects.filter(pk__in=[row.pk for row in visible]).order_by("-common", "code")


def wallet_currencies(*, mode: PrivacyMode) -> QuerySet[Currency]:
    currency_ids = wallet_rows(mode=mode).order_by().values("currency_id").distinct()
    return currency_options(mode=mode).filter(pk__in=currency_ids)


def category_rows() -> QuerySet[Category]:
    return Category.objects.select_related("parent")


def list_categories(*, flow: CategoryFlow | None = None) -> list[Category]:
    rows = category_rows()
    if flow is not None:
        rows = rows.filter(flow=flow)
    by_parent: dict[UUID | None, list[Category]] = defaultdict(list)
    for row in sorted(rows.order_by("pk"), key=lambda category: vietnamese_sort_key(category.name)):
        by_parent[row.parent_id].append(row)
    ordered: list[Category] = []
    for root in by_parent[None]:
        ordered.extend((root, *by_parent[root.pk]))
    return ordered


def ordered_category_rows() -> QuerySet[Category]:
    """The tree's display order for callers that still need a queryset."""
    categories = list_categories()
    rank = Case(
        *(When(pk=category.pk, then=position) for position, category in enumerate(categories)),
        default=len(categories),
    )
    return category_rows().alias(tree_order=rank).order_by("tree_order", "pk")


def get_category(category_id: UUID) -> Category:
    category = category_rows().filter(pk=category_id).first()
    if category is None:
        raise CategoryNotFound
    return category


def ledger_rows(*, mode: PrivacyMode) -> QuerySet[LedgerEntry]:
    rows = LedgerEntry.objects.select_related(
        "wallet__currency", "to_wallet__currency", "category__parent", "mail"
    )
    return vault.visible_links(rows, mode=mode, ends=("wallet", "to_wallet"))


def list_ledger_entries(
    *, mode: PrivacyMode, wallet_id: UUID | None = None, flow: LedgerFlow | None = None,
    category_id: UUID | None = None, date_from: date | None = None, date_to: date | None = None,
) -> QuerySet[LedgerEntry]:  # fmt: skip
    rows = ledger_rows(mode=mode)
    if wallet_id is not None:
        rows = filter_ledger_wallet(rows, wallet_id)
    if flow is not None:
        rows = rows.filter(flow=flow)
    if category_id is not None:
        rows = filter_ledger_category(rows, category_id)
    if date_from is not None:
        rows = rows.filter(occurred_on__gte=date_from)
    if date_to is not None:
        rows = rows.filter(occurred_on__lte=date_to)
    return rows.order_by("-occurred_on", "-pk")


def get_ledger_entry(entry_id: UUID, *, mode: PrivacyMode) -> LedgerEntry:
    entry = ledger_rows(mode=mode).filter(pk=entry_id).first()
    if entry is None:
        raise LedgerEntryNotFound
    return entry


def stored_wallet(wallet_id: UUID) -> Wallet | None:
    """The wallet as it is here, in the trash too: for the sync checks, never for a page."""
    return Wallet.objects.filter(pk=wallet_id).first()


def wallet_has_entries(wallet_id: UUID) -> bool:
    """Whether any transaction names this wallet on either side, visible or not."""
    return LedgerEntry.objects.filter(Q(wallet_id=wallet_id) | Q(to_wallet_id=wallet_id)).exists()


def wallet_has_repeats(wallet_id: UUID) -> bool:
    """Whether any repeat names this wallet on either side, visible or not."""
    return Recurring.objects.filter(Q(wallet_id=wallet_id) | Q(to_wallet_id=wallet_id)).exists()


def wallet_entry_dates(wallet_id: UUID) -> date | None:
    """Earliest transaction for guards, including transfers to or from trashed wallets."""
    return (
        LedgerEntry.objects.filter(Q(wallet_id=wallet_id) | Q(to_wallet_id=wallet_id))
        .order_by("occurred_on")
        .values_list("occurred_on", flat=True)
        .first()
    )


def categories_with_ledger_entries(category_ids: Sequence[UUID]) -> set[UUID]:
    """Entries of trashed wallets count too: their category is protected as well."""
    return {
        category_id
        for category_id in LedgerEntry.objects.filter(category_id__in=category_ids)
        .values_list("category_id", flat=True)
        .distinct()
        if category_id is not None
    }


def categories_with_recurring(category_ids: Sequence[UUID]) -> set[UUID]:
    """Repeats of trashed wallets count too: their category is protected as well."""
    return {
        category_id
        for category_id in Recurring.objects.filter(category_id__in=category_ids)
        .values_list("category_id", flat=True)
        .distinct()
        if category_id is not None
    }


def taken_entry_ids() -> set[UUID]:
    """Transaction ids held by any recorded turn, including repeats whose wallet is in the
    trash: returns ids only so nothing about a repeat whose wallet is in the trash shows,
    and a restored wallet's repeat never loses its transaction to another day."""
    return {
        entry_id
        for entry_id in RecurringTurn.objects.filter(
            state=TurnState.RECORDED, entry_id__isnull=False
        ).values_list("entry_id", flat=True)
        if entry_id is not None
    }


def ledger_sum(
    rows: QuerySet[LedgerEntry], flow: LedgerFlow, *, wallet_field: str, amount_field: str,
    period: Q | None = None,
) -> Coalesce:  # fmt: skip
    """Sum a ledger supplied by the caller for an outer wallet and optional period."""
    total = (
        rows.filter(flow=flow, **{wallet_field: OuterRef("pk")})
        .order_by()
        .values(wallet_field)
        .annotate(total=Sum(amount_field, filter=period))
        .values("total")
    )
    return Coalesce(Subquery(total), 0, output_field=BigIntegerField())


def with_ledger_wallet_names(
    rows: QuerySet[LedgerEntry], *, mode: PrivacyMode
) -> QuerySet[LedgerEntry]:
    wallets = wallet_rows(mode=mode)
    return rows.annotate(
        **{
            "wallet_name": Subquery(
                wallets.filter(pk=OuterRef("wallet_id")).values(vault.PRIMARY_NAME)
            ),
            "to_wallet_name": Subquery(
                wallets.filter(pk=OuterRef("to_wallet_id")).values(vault.PRIMARY_NAME)
            ),
        }
    )


def filter_ledger_wallet(rows: QuerySet[LedgerEntry], wallet_id: UUID) -> QuerySet[LedgerEntry]:
    return rows.filter(Q(wallet_id=wallet_id) | Q(to_wallet_id=wallet_id))


def filter_ledger_currency(rows: QuerySet[LedgerEntry], code: str) -> QuerySet[LedgerEntry]:
    return rows.filter(wallet__currency__code=code)


def filter_ledger_category(rows: QuerySet[LedgerEntry], category_id: UUID) -> QuerySet[LedgerEntry]:
    return rows.filter(Q(category_id=category_id) | Q(category__parent_id=category_id))


def filter_ledger_period(
    rows: QuerySet[LedgerEntry], first: date, last: date
) -> QuerySet[LedgerEntry]:
    return rows.filter(occurred_on__range=(first, last))


def filter_ledger_source(rows: QuerySet[LedgerEntry], source: str) -> QuerySet[LedgerEntry]:
    if source not in LedgerSource.values:
        return rows.none()
    return rows.filter(source=source)


def recurring_rows(*, mode: PrivacyMode) -> QuerySet[Recurring]:
    rows = Recurring.objects.select_related(
        "wallet__currency", "to_wallet__currency", "category__parent"
    )
    return vault.visible_links(rows, mode=mode, ends=("wallet", "to_wallet"))


def with_recurring_wallet_names(
    rows: QuerySet[Recurring], *, mode: PrivacyMode
) -> QuerySet[Recurring]:
    wallets = wallet_rows(mode=mode)
    return rows.annotate(
        **{
            "wallet_name": Subquery(
                wallets.filter(pk=OuterRef("wallet_id")).values(vault.PRIMARY_NAME)
            ),
            "to_wallet_name": Subquery(
                wallets.filter(pk=OuterRef("to_wallet_id")).values(vault.PRIMARY_NAME)
            ),
        }
    )


def recurring_turn_rows(*, mode: PrivacyMode) -> QuerySet[RecurringTurn]:
    visible_recurring = recurring_rows(mode=mode).values("pk")
    return RecurringTurn.objects.select_related(
        "recurring__wallet__currency",
        "recurring__to_wallet__currency",
        "recurring__category__parent",
        "entry__wallet__currency",
        "entry__to_wallet__currency",
        "entry__category__parent",
    ).filter(recurring_id__in=visible_recurring)


def ledger_category_options() -> QuerySet[Category]:
    return ordered_category_rows().order_by("flow", F("tree_order"), "pk")


def wallet_check_rows(*, mode: PrivacyMode) -> QuerySet[WalletCheck]:
    rows = WalletCheck.objects.select_related("wallet__currency")
    return vault.visible_links(rows, mode=mode, ends=("wallet",)).order_by("-checked_on", "-pk")


def get_wallet_check(
    check_id: UUID, *, mode: PrivacyMode, wallet_id: UUID | None = None
) -> WalletCheck:
    rows = wallet_check_rows(mode=mode).filter(pk=check_id)
    if wallet_id is not None:
        rows = rows.filter(wallet_id=wallet_id)
    check = rows.first()
    if check is None:
        raise WalletCheckNotFound
    return check


def budget_rows(*, mode: PrivacyMode) -> QuerySet[Budget]:
    del mode  # finance has no hidden record
    return Budget.objects.select_related("category__parent", "currency")


def bank_mail_rows(*, mode: PrivacyMode) -> QuerySet[BankMail]:
    del mode  # finance has no hidden record
    return BankMail.objects.all()


def bank_mail_exists(*, mail_id: UUID, message_id: str) -> bool:
    """Whether a bank mail with this id or Gmail message_id is already stored here."""
    return BankMail.objects.filter(Q(pk=mail_id) | Q(message_id=message_id)).exists()


def known_mailboxes(*, mode: PrivacyMode) -> set[str]:
    """Fingerprints of mailboxes that have non-'Thư khác' mails stored here."""
    return set(
        bank_mail_rows(mode=mode)
        .exclude(state=MailState.OTHER)
        .exclude(mailbox="")
        .values_list("mailbox", flat=True)
        .distinct()
    )


def existing_mail_message_ids(message_ids: Collection[str], *, mode: PrivacyMode) -> set[str]:
    """Subset of `message_ids` already stored in `BankMail`, queried in SQLite-safe chunks."""
    unique_ids = list(dict.fromkeys(message_ids))
    if not unique_ids:
        return set()
    found: set[str] = set()
    rows = bank_mail_rows(mode=mode)
    for chunk in batched(unique_ids, 400, strict=False):
        found.update(rows.filter(message_id__in=list(chunk)).values_list("message_id", flat=True))
    return found


def mail_reading_row(*, mode: PrivacyMode) -> MailReading | None:
    """This machine's single Gmail reading status row, or None before any connection/read."""
    del mode  # finance has no hidden record
    return MailReading.objects.first()


def mail_ids_with_entries(mail_ids: Collection[UUID]) -> set[UUID]:
    """Mail ids that already have a transaction, including transactions of trashed wallets:
    returns ids only so a mail with a transaction is never treated as unentered."""
    unique_ids = list(dict.fromkeys(mail_ids))
    if not unique_ids:
        return set()
    return {
        mail_id
        for mail_id in LedgerEntry.objects.filter(mail_id__in=unique_ids).values_list(
            "mail_id", flat=True
        )
        if mail_id is not None
    }


def default_currency(*, mode: PrivacyMode) -> Currency:
    return currency_options(mode=mode).get(code=DEFAULT_CURRENCY_CODE)


def get_currency(currency_id: UUID, *, mode: PrivacyMode) -> Currency:
    return cast(Currency, vault.get_reference(vault.ReferenceList.CURRENCY, currency_id, mode=mode))


def budget_currencies(*, mode: PrivacyMode) -> list[Currency]:
    """VND plus currencies used by open visible wallets or any budget, VND first then by code."""
    open_ids = (
        wallet_rows(mode=mode).filter(closed=False).order_by().values_list("currency_id", flat=True)
    )
    budget_ids = budget_rows(mode=mode).order_by().values_list("currency_id", flat=True).distinct()
    currencies = list(
        currency_options(mode=mode).filter(
            Q(code=DEFAULT_CURRENCY_CODE) | Q(pk__in=open_ids) | Q(pk__in=budget_ids)
        )
    )
    return sorted(currencies, key=lambda row: (row.code != DEFAULT_CURRENCY_CODE, row.code))
