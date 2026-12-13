"""Mode-aware reads for wallets and categories."""

from collections import defaultdict
from collections.abc import Sequence
from uuid import UUID

from django.db.models import Case, QuerySet, When

from apps.finance.models import Category, CategoryFlow, Wallet, WalletType
from apps.vault import selectors as vault
from apps.vault.models import Currency
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key

_WALLET_TYPE_ORDER = {kind: order for order, kind in enumerate(WalletType.values)}


class CategoryNotFound(vault.NotFoundError):
    """No category this mode can see with this id."""


def wallet_rows(*, mode: PrivacyMode, tag_ids: Sequence[UUID] = ()) -> QuerySet[Wallet]:
    return vault.entry_rows(Wallet.objects.select_related("currency"), mode=mode, tag_ids=tag_ids)


def ordered_wallet_admin_rows(*, mode: PrivacyMode) -> QuerySet[Wallet]:
    rank = Case(
        *(When(wallet_type=kind, then=position) for kind, position in _WALLET_TYPE_ORDER.items()),
        default=len(_WALLET_TYPE_ORDER),
    )
    return wallet_rows(mode=mode).order_by("closed", rank, "pk")


def _wallet_sort_key(wallet: Wallet) -> tuple[bool, int, tuple[object, ...]]:
    return (
        wallet.closed,
        _WALLET_TYPE_ORDER.get(wallet.wallet_type, len(_WALLET_TYPE_ORDER)),
        vietnamese_sort_key(getattr(wallet, vault.PRIMARY_NAME, "") or ""),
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
    return sorted(rows.order_by("pk"), key=_wallet_sort_key)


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


def category_rows(*, mode: PrivacyMode) -> QuerySet[Category]:
    rows = Category.objects.all()
    return rows if mode is PrivacyMode.PRIVATE else rows.none()


def list_categories(*, mode: PrivacyMode, flow: CategoryFlow | None = None) -> list[Category]:
    rows = category_rows(mode=mode)
    if flow is not None:
        rows = rows.filter(flow=flow)
    by_parent: dict[UUID | None, list[Category]] = defaultdict(list)
    for row in sorted(rows.order_by("pk"), key=lambda category: vietnamese_sort_key(category.name)):
        by_parent[row.parent_id].append(row)
    ordered: list[Category] = []
    for root in by_parent[None]:
        ordered.extend((root, *by_parent[root.pk]))
    return ordered


def ordered_category_rows(*, mode: PrivacyMode) -> QuerySet[Category]:
    """The tree's display order for callers that still need a queryset."""
    categories = list_categories(mode=mode)
    rank = Case(
        *(When(pk=category.pk, then=position) for position, category in enumerate(categories)),
        default=len(categories),
    )
    return category_rows(mode=mode).order_by(rank, "pk")


def get_category(category_id: UUID, *, mode: PrivacyMode) -> Category:
    category = category_rows(mode=mode).filter(pk=category_id).first()
    if category is None:
        raise CategoryNotFound
    return category
