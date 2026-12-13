"""Wallet and category HTTP routes (docs/modules/finance.md → API)."""

from uuid import UUID

from django.http import HttpRequest
from ninja import Query, Router, Status

from apps.finance import selectors, services
from apps.finance.models import Category, CategoryFlow, Wallet, WalletType
from apps.finance.schemas import (
    CategoryIn,
    CategoryOut,
    CategoryPatch,
    WalletDetailOut,
    WalletIn,
    WalletOut,
    WalletPatch,
)
from apps.vault import services as vault
from apps.vault.schemas import MAX_TAG_FILTER, ErrorOut
from shared.privacy import request_mode

wallets_router = Router(tags=["finance"])
categories_router = Router(tags=["finance"])


@wallets_router.get("", response=list[WalletOut], summary="Wallets visible in this mode")
def list_wallets(
    request: HttpRequest,
    type: WalletType | None = None,
    currency: UUID | None = None,
    closed: bool | None = None,
    tags: list[UUID] = Query([], max_length=MAX_TAG_FILTER),  # type: ignore[type-arg]  # noqa: B008
) -> list[Wallet]:
    return selectors.list_wallets(
        mode=request_mode(request), wallet_type=type, currency_id=currency, closed=closed,
        tag_ids=tags,
    )  # fmt: skip


@wallets_router.post(
    "", response={201: WalletDetailOut, 400: ErrorOut, 404: ErrorOut}, summary="Add wallet"
)
def create_wallet(request: HttpRequest, payload: WalletIn) -> Status[Wallet]:
    mode = request_mode(request)
    wallet = services.create_wallet(
        mode=mode, now=vault.clock.now(),
        names=[vault.NewName(n.text, n.language) for n in payload.names],
        wallet_type=payload.wallet_type, currency_id=payload.currency,
        opening_balance=payload.opening_balance, opened_on=payload.opened_on, note=payload.note,
    )  # fmt: skip
    return Status(201, selectors.with_wallet_details(wallet, mode=mode))


@wallets_router.get(
    "/{entry_id}", response={200: WalletDetailOut, 404: ErrorOut}, summary="One wallet"
)
def get_wallet(request: HttpRequest, entry_id: UUID) -> Wallet:
    mode = request_mode(request)
    return selectors.with_wallet_details(selectors.get_wallet(entry_id, mode=mode), mode=mode)


@wallets_router.patch(
    "/{entry_id}",
    response={200: WalletDetailOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change wallet",
)
def update_wallet(request: HttpRequest, entry_id: UUID, payload: WalletPatch) -> Wallet:
    mode = request_mode(request)
    wallet = services.update_wallet(
        entry_id, mode=mode, now=vault.clock.now(), changes=payload.model_dump(exclude_unset=True)
    )
    return selectors.with_wallet_details(wallet, mode=mode)


@categories_router.get("", response=list[CategoryOut], summary="Category tree visible in this mode")
def list_categories(request: HttpRequest, flow: CategoryFlow | None = None) -> list[Category]:
    return selectors.list_categories(mode=request_mode(request), flow=flow)


@categories_router.post(
    "", response={201: CategoryOut, 400: ErrorOut, 404: ErrorOut}, summary="Add category"
)
def create_category(request: HttpRequest, payload: CategoryIn) -> Status[Category]:
    category = services.create_category(
        mode=request_mode(request), name=payload.name, flow=payload.flow, parent_id=payload.parent
    )
    return Status(201, category)


@categories_router.patch(
    "/{category_id}",
    response={200: CategoryOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change category",
)
def update_category(request: HttpRequest, category_id: UUID, payload: CategoryPatch) -> Category:
    return services.update_category(
        category_id, mode=request_mode(request), changes=payload.model_dump(exclude_unset=True)
    )


@categories_router.delete(
    "/{category_id}", response={204: None, 400: ErrorOut, 404: ErrorOut}, summary="Delete category"
)
def delete_category(request: HttpRequest, category_id: UUID) -> Status[None]:
    services.delete_category(category_id, mode=request_mode(request))
    return Status(204, None)
