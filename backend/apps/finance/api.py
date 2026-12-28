"""Wallet, category and ledger HTTP routes (docs/modules/finance.md → API)."""

from uuid import UUID

from django.db.models import QuerySet
from django.http import HttpRequest
from django.utils import timezone
from ninja import Query, Router, Status
from ninja.pagination import LimitOffsetPagination, paginate

from apps.finance import budgets, checks, duplicates, periods, reports, selectors, services
from apps.finance.models import Category, CategoryFlow, LedgerEntry, Wallet, WalletType
from apps.finance.schemas import (
    BudgetFilters,
    BudgetPageOut,
    BudgetsPutIn,
    CategoryIn,
    CategoryOut,
    CategoryPatch,
    DuplicateGroupOut,
    LedgerFilters,
    LedgerIn,
    LedgerOut,
    LedgerPatch,
    NotDuplicatesIn,
    ReportFilters,
    ReportOut,
    WalletCheckDetailOut,
    WalletCheckIn,
    WalletCheckOut,
    WalletDetailOut,
    WalletIn,
    WalletOut,
    WalletPatch,
    check_detail_payload,
)
from apps.vault import services as vault
from apps.vault.schemas import MAX_TAG_FILTER, ErrorOut
from shared.privacy import nsfw_only, request_mode

wallets_router = Router(tags=["finance"])
categories_router = Router(tags=["finance"])
ledger_router = Router(tags=["finance"])
budgets_router = Router(tags=["finance"])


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
    vault.check_nsfw(Wallet.entry_kind(), mode=mode, nsfw=nsfw_only(request))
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


@wallets_router.get(
    "/{entry_id}/checks",
    response={200: list[WalletCheckOut], 404: ErrorOut},
    summary="Wallet checks",
)
def list_wallet_checks(request: HttpRequest, entry_id: UUID) -> list[WalletCheckOut]:
    return [
        WalletCheckOut.from_result(result)
        for result in checks.wallet_checks(entry_id, mode=request_mode(request))
    ]


@wallets_router.post(
    "/{entry_id}/checks",
    response={201: WalletCheckDetailOut, 400: ErrorOut, 404: ErrorOut},
    summary="Add wallet check",
)
def create_wallet_check(
    request: HttpRequest, entry_id: UUID, payload: WalletCheckIn
) -> Status[dict[str, object]]:
    mode = request_mode(request)
    check = services.create_wallet_check(
        entry_id,
        mode=mode,
        now=vault.clock.now(),
        balance=payload.balance,
        checked_on=payload.checked_on,
    )
    detail = checks.check_detail(check.pk, mode=mode, wallet_id=entry_id)
    return Status(201, check_detail_payload(detail))


@wallets_router.get(
    "/{entry_id}/checks/{check_id}",
    response={200: WalletCheckDetailOut, 404: ErrorOut},
    summary="One wallet check",
)
def get_wallet_check(request: HttpRequest, entry_id: UUID, check_id: UUID) -> dict[str, object]:
    detail = checks.check_detail(check_id, mode=request_mode(request), wallet_id=entry_id)
    return check_detail_payload(detail)


@wallets_router.delete(
    "/{entry_id}/checks/{check_id}",
    response={204: None, 404: ErrorOut},
    summary="Delete wallet check",
)
def delete_wallet_check(request: HttpRequest, entry_id: UUID, check_id: UUID) -> Status[None]:
    services.delete_wallet_check(check_id, mode=request_mode(request), wallet_id=entry_id)
    return Status(204, None)


@categories_router.get("", response=list[CategoryOut], summary="Category tree")
def list_categories(request: HttpRequest, flow: CategoryFlow | None = None) -> list[Category]:
    return selectors.list_categories(flow=flow)


@categories_router.post(
    "", response={201: CategoryOut, 400: ErrorOut, 404: ErrorOut}, summary="Add category"
)
def create_category(request: HttpRequest, payload: CategoryIn) -> Status[Category]:
    category = services.create_category(
        name=payload.name, flow=payload.flow, parent_id=payload.parent
    )
    return Status(201, category)


@categories_router.patch(
    "/{category_id}",
    response={200: CategoryOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change category",
)
def update_category(request: HttpRequest, category_id: UUID, payload: CategoryPatch) -> Category:
    return services.update_category(category_id, changes=payload.model_dump(exclude_unset=True))


@categories_router.delete(
    "/{category_id}", response={204: None, 400: ErrorOut, 404: ErrorOut}, summary="Delete category"
)
def delete_category(request: HttpRequest, category_id: UUID) -> Status[None]:
    services.delete_category(category_id)
    return Status(204, None)


@ledger_router.get("", response=list[LedgerOut], summary="Ledger entries visible in this mode")
@paginate(LimitOffsetPagination)
def list_ledger_entries(
    request: HttpRequest, filters: Query[LedgerFilters]
) -> QuerySet[LedgerEntry]:
    return selectors.list_ledger_entries(
        mode=request_mode(request), wallet_id=filters.wallet, flow=filters.flow,
        category_id=filters.category, date_from=filters.date_from, date_to=filters.date_to,
    )  # fmt: skip


@ledger_router.post(
    "", response={201: LedgerOut, 400: ErrorOut, 404: ErrorOut}, summary="Add ledger entry"
)
def create_ledger_entry(request: HttpRequest, payload: LedgerIn) -> Status[LedgerEntry]:
    entry = services.create_ledger_entry(
        mode=request_mode(request), now=vault.clock.now(), flow=payload.flow,
        wallet_id=payload.wallet, amount=payload.amount, category_id=payload.category,
        to_wallet_id=payload.to_wallet,
        to_amount=payload.to_amount, occurred_on=payload.occurred_on, note=payload.note,
    )  # fmt: skip
    return Status(201, entry)


@ledger_router.get("/report", response={200: ReportOut, 400: ErrorOut}, summary="Ledger report")
def get_ledger_report(request: HttpRequest, filters: Query[ReportFilters]) -> ReportOut:
    today = timezone.localdate(vault.clock.now())
    period = periods.parse_period(filters.kind, filters.to_params(), today=today)
    return ReportOut.from_report(
        reports.report(mode=request_mode(request), period=period, today=today)
    )


@ledger_router.get(
    "/duplicates", response=list[DuplicateGroupOut], summary="Possible duplicate ledger entries"
)
def list_duplicate_ledger_entries(request: HttpRequest) -> list[dict[str, tuple[LedgerEntry, ...]]]:
    found = duplicates.duplicate_groups(mode=request_mode(request))
    return [{"entries": group} for group in found.groups]


@ledger_router.post(
    "/not-duplicates",
    response={204: None, 404: ErrorOut},
    summary="Mark ledger entries as not duplicates",
)
def mark_not_duplicates(request: HttpRequest, payload: NotDuplicatesIn) -> Status[None]:
    services.mark_not_duplicates(payload.entries, mode=request_mode(request))
    return Status(204, None)


@ledger_router.get(
    "/{entry_id}", response={200: LedgerOut, 404: ErrorOut}, summary="One ledger entry"
)
def get_ledger_entry(request: HttpRequest, entry_id: UUID) -> LedgerEntry:
    return selectors.get_ledger_entry(entry_id, mode=request_mode(request))


@ledger_router.patch(
    "/{entry_id}",
    response={200: LedgerOut, 400: ErrorOut, 404: ErrorOut},
    summary="Change ledger entry",
)
def update_ledger_entry(request: HttpRequest, entry_id: UUID, payload: LedgerPatch) -> LedgerEntry:
    return services.update_ledger_entry(
        entry_id,
        mode=request_mode(request),
        now=vault.clock.now(),
        changes=payload.model_dump(exclude_unset=True),
    )


@ledger_router.delete(
    "/{entry_id}", response={204: None, 400: ErrorOut, 404: ErrorOut}, summary="Delete ledger entry"
)
def delete_ledger_entry(request: HttpRequest, entry_id: UUID) -> Status[None]:
    services.delete_ledger_entry(entry_id, mode=request_mode(request))
    return Status(204, None)


@budgets_router.get(
    "", response={200: BudgetPageOut, 400: ErrorOut, 404: ErrorOut}, summary="Monthly budgets"
)
def get_budgets(request: HttpRequest, filters: Query[BudgetFilters]) -> BudgetPageOut:
    mode = request_mode(request)
    today = timezone.localdate(vault.clock.now())
    month = budgets.parse_budget_month(filters.month, today=today)
    currency_id = (
        filters.currency
        if filters.currency is not None
        else selectors.default_currency(mode=mode).pk
    )
    page = budgets.budget_page(mode=mode, month=month, currency_id=currency_id)
    return BudgetPageOut.from_page(page, editable=budgets.is_editable_month(month, today=today))


@budgets_router.put(
    "", response={200: BudgetPageOut, 400: ErrorOut, 404: ErrorOut}, summary="Set monthly budgets"
)
def put_budgets(request: HttpRequest, payload: BudgetsPutIn) -> BudgetPageOut:
    mode = request_mode(request)
    now = vault.clock.now()
    today = timezone.localdate(now)
    services.set_budgets(
        mode=mode,
        now=now,
        month=payload.month,
        currency_id=payload.currency,
        amounts={item.category: item.amount for item in payload.budgets},
        only_this_month=payload.only_this_month,
    )
    page = budgets.budget_page(mode=mode, month=payload.month, currency_id=payload.currency)
    return BudgetPageOut.from_page(
        page, editable=budgets.is_editable_month(payload.month, today=today)
    )
