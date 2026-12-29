"""Admin views and review context for bank e-mails ('Từ thư ngân hàng' and 'Thư ngân hàng')."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field
from datetime import date
from typing import TYPE_CHECKING, Any
from urllib.parse import urlencode
from uuid import UUID

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.db import transaction
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
    QueryDict,
)
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone

from apps.finance import displays, mails, selectors, services
from apps.finance.admin.helpers import notify_entries_budgets, single_value
from apps.finance.admin.mail_box import localhost_redirect_url, mail_box_context
from apps.finance.models import CategoryFlow, LedgerEntry, LedgerFlow
from apps.vault import selectors as vault_reads
from apps.vault import services as vault
from apps.vault.admin_kit import STALE_CHECK_FIELD
from shared.money import format_amount
from shared.privacy import PrivacyMode, request_mode

NO_ROW_PICKED_MESSAGE = "Chọn “Ghi” ở các dòng muốn ghi trước."
MAIL_SKIPPED_MESSAGE = "Đã bỏ qua thư này."
MAIL_REOPENED_MESSAGE = "Đã đưa thư về Cần xem lại."
GMAIL_HELP_TEXT = "Không thấy thư? Tìm trong Gmail theo ngày và nơi nhận."
_GMAIL_URL_PREFIX = "https://mail.google.com/mail/#all/"
_PICK_PREFIX = "pick_"
_STATE_PREFIX = "state_"
_TAIL_WALLET_PREFIX = "tail_wallet_"

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    class _LedgerAdminBase(admin.ModelAdmin[LedgerEntry]):
        def _render_review_page(
            self,
            request: HttpRequest,
            *,
            mode: PrivacyMode,
            today: date,
            typed_amounts: dict[tuple[UUID, date], str] | None = None,
            row_errors: dict[tuple[UUID, date], str] | None = None,
            mail_posted: Mapping[UUID, PostedMailRow] | None = None,
            tail_wallets: Mapping[str, str] | None = None,
        ) -> TemplateResponse: ...
else:
    _LedgerAdminBase = object


@dataclass(frozen=True, slots=True)
class PostedMailRow:
    """Posted values of one row in the mail review form, preserved when the row stays waiting."""

    state: str
    picked: bool
    amount: str | None = field(repr=False)
    wallet: str | None
    target: str
    remember: bool
    prior_amount: str | None = field(default=None, repr=False)
    prior_target: str | None = None
    prior_remember: bool | None = None
    error: str = field(default="", repr=False)
    changed_meanwhile: bool = False


@dataclass(frozen=True, slots=True)
class _OptionView:
    value: str
    label: str = field(repr=False)


@dataclass(frozen=True, slots=True)
class _UnknownTailView:
    tail: str
    question: str = field(repr=False)
    selected_wallet: str = ""


@dataclass(frozen=True, slots=True)
class _WaitingMailRowView:
    mail_id: UUID
    date_text: str
    summary_text: str = field(repr=False)
    wallet_text: str = field(repr=False)
    wallet_options: tuple[_OptionView, ...]
    selected_wallet: str
    has_amount_input: bool
    amount_input: str = field(repr=False)
    wallet_currency: str
    foreign_display: str = field(repr=False)
    amount_display: str = field(repr=False)
    target_options: tuple[_OptionView, ...]
    selected_target: str
    show_remember: bool
    remember_checked: bool
    can_pick: bool
    picked: bool
    state: str
    reason_text: str = field(repr=False)
    error: str = field(repr=False)
    edit_url: str
    skip_url: str
    gmail_url: str


@dataclass(frozen=True, slots=True)
class _SkippedMailRowView:
    date_text: str
    kind_text: str
    summary_text: str = field(repr=False)
    amount_display: str = field(repr=False)
    state: str
    reopen_url: str
    gmail_url: str


@dataclass(frozen=True, slots=True)
class _OtherMailRowView:
    date_text: str
    subject: str = field(repr=False)


def _parse_uuid(raw: str | None) -> UUID | None:
    if not raw:
        return None
    try:
        return UUID(raw)
    except ValueError:
        return None


def _wallet_name(wallet: object) -> str:
    return str(getattr(wallet, vault_reads.PRIMARY_NAME, "") or "")


def _gmail_url(message_id: str) -> str:
    return f"{_GMAIL_URL_PREFIX}{message_id}"


def _default_amount(row: mails.WaitingMailRow) -> str:
    if row.wallet is not None and not row.wallets and row.amount is not None:
        return format_amount(row.amount, minor_units=row.wallet.currency.minor_units)
    return ""


def _default_target(row: mails.WaitingMailRow) -> str:
    if row.target is None:
        return ""
    if row.target.flow is LedgerFlow.EXPENSE and row.target.category_id is not None:
        return f"c:{row.target.category_id}"
    if row.target.flow is LedgerFlow.TRANSFER and row.target.to_wallet_id is not None:
        return f"w:{row.target.to_wallet_id}"
    return ""


def _resolved_row_inputs(
    row: mails.WaitingMailRow,
    *,
    posted_row: PostedMailRow | None,
    default_amount: str,
    default_target: str,
    offered_targets: frozenset[str],
) -> tuple[bool, str, str, str, bool, str]:
    """Return `(picked, amount_input, selected_wallet, selected_target, remember, error)`."""
    if posted_row is None:
        return False, default_amount, "", default_target, row.remember, ""

    if posted_row.state != row.state or posted_row.changed_meanwhile:
        kept_target = (
            posted_row.target
            if posted_row.target and posted_row.target in offered_targets
            else default_target
        )
        error = posted_row.error if posted_row.picked else ""
        return False, default_amount, "", kept_target, row.remember, error

    if posted_row.picked:
        return (
            True,
            posted_row.amount if posted_row.amount is not None else default_amount,
            posted_row.wallet if posted_row.wallet is not None else "",
            posted_row.target,
            posted_row.remember,
            posted_row.error,
        )

    amount_input = (
        default_amount
        if posted_row.amount is None or posted_row.amount == posted_row.prior_amount
        else posted_row.amount
    )
    selected_wallet = posted_row.wallet if posted_row.wallet else ""
    selected_target = (
        default_target if posted_row.target == posted_row.prior_target else posted_row.target
    )
    remember = (
        row.remember if posted_row.remember == posted_row.prior_remember else posted_row.remember
    )
    return False, amount_input, selected_wallet, selected_target, remember, ""


def mail_review_context(
    request: HttpRequest,
    *,
    mode: PrivacyMode,
    can_change: bool,
    can_add: bool,
    posted: Mapping[UUID, PostedMailRow] | None = None,
    tail_wallets: Mapping[str, str] | None = None,
) -> dict[str, Any]:
    """Build template context for the 'Từ thư ngân hàng' section of 'Cần xem lại'."""
    with transaction.atomic():
        waiting = mails.waiting_rows(mode=mode)
        unknown_tails = mails.unknown_waiting_tails(mode=mode)
        open_wallets = selectors.list_wallets(mode=mode, closed=False)
        expense_categories = selectors.list_categories(flow=CategoryFlow.EXPENSE)
        minor_units = {c.code: c.minor_units for c in selectors.currency_options(mode=mode)}

    add_url = reverse("admin:finance_ledgerentry_add")
    can_set_tail = can_change and request.user.has_perm("finance.change_wallet")
    tail_wallet_options = tuple(
        _OptionView(value=str(w.pk), label=f"{_wallet_name(w)} · {w.currency.code}")
        for w in open_wallets
    )
    offered_tail_wallets = frozenset(opt.value for opt in tail_wallet_options)
    unknown_tail_views = tuple(
        _UnknownTailView(
            tail=tail,
            question=displays.unknown_tail_question(tail, kind),
            selected_wallet=tail_wallets.get(tail, "") if tail_wallets is not None else "",
        )
        for tail, kind in unknown_tails.items()
    )
    mail_has_unsaved = can_set_tail and any(
        item.selected_wallet in offered_tail_wallets for item in unknown_tail_views
    )
    category_options = tuple(
        _OptionView(
            value=f"c:{cat.pk}",
            label=f"{cat.get_flow_display()} · {displays.category_path(cat)}",
        )
        for cat in expense_categories
    )

    row_views: list[_WaitingMailRowView] = []
    for row in waiting.rows:
        mail = row.mail
        posted_row = posted.get(mail.pk) if posted is not None else None
        has_wallet_list = bool(row.wallets)
        can_pick = can_change and can_add and (row.wallet is not None or has_wallet_list)

        wallet_options = tuple(
            _OptionView(value=str(w.pk), label=f"{_wallet_name(w)} · {w.currency.code}")
            for w in row.wallets
        )
        if row.wallet is not None:
            dest_wallets = [
                w
                for w in open_wallets
                if w.currency_id == row.wallet.currency_id and w.pk != row.wallet.pk
            ]
        elif has_wallet_list:
            dest_wallets = [
                w
                for w in open_wallets
                if not mail.currency_code or w.currency.code == mail.currency_code
            ]
        else:
            dest_wallets = []

        target_options = (
            *category_options,
            *(
                _OptionView(value=f"w:{w.pk}", label=f"Chuyển đến: {_wallet_name(w)}")
                for w in dest_wallets
            ),
        )
        offered_wallets = frozenset(opt.value for opt in wallet_options)
        offered_targets = frozenset(opt.value for opt in target_options)
        has_amount_input = row.wallet is not None and not has_wallet_list
        show_remember = mails.can_teach(mail)
        default_amount = _default_amount(row)
        default_target = _default_target(row)
        (
            picked,
            amount_input,
            selected_wallet,
            selected_target,
            remember_checked,
            error,
        ) = _resolved_row_inputs(
            row,
            posted_row=posted_row,
            default_amount=default_amount,
            default_target=default_target,
            offered_targets=offered_targets,
        )
        if can_pick and (
            picked
            or (has_amount_input and amount_input != default_amount)
            or (has_wallet_list and selected_wallet in offered_wallets)
            or selected_target != default_target
            or (show_remember and remember_checked != row.remember)
        ):
            mail_has_unsaved = True

        raw_amount_display = displays.mail_amount_display(
            mail.amount_text, mail.currency_code, minor_units=minor_units
        )
        foreign_display = raw_amount_display if row.is_foreign else ""
        amount_display = raw_amount_display or "—"

        edit_query = urlencode({"mail": str(mail.pk), "state": row.state})
        row_views.append(
            _WaitingMailRowView(
                mail_id=mail.pk,
                date_text=f"{row.day:%d/%m/%Y}",
                summary_text=row.note or row.payee_display or "—",
                wallet_text=_wallet_name(row.wallet) if row.wallet is not None else "",
                wallet_options=wallet_options,
                selected_wallet=selected_wallet,
                has_amount_input=has_amount_input,
                amount_input=amount_input,
                wallet_currency=row.wallet.currency.code if row.wallet is not None else "",
                foreign_display=foreign_display,
                amount_display=amount_display,
                target_options=target_options,
                selected_target=selected_target,
                show_remember=show_remember,
                remember_checked=remember_checked,
                can_pick=can_pick,
                picked=picked,
                state=row.state,
                reason_text=displays.waiting_reason_text(row),
                error=error,
                edit_url=f"{add_url}?{edit_query}",
                skip_url=reverse("admin:finance_ledger_review_mail_skip", args=[mail.pk]),
                gmail_url=_gmail_url(mail.message_id),
            )
        )

    return {
        "unknown_tails": unknown_tail_views,
        "tail_wallet_options": tail_wallet_options,
        "can_set_tail": can_set_tail,
        "mail_rows": tuple(row_views),
        "mail_total": waiting.total,
        "mail_any_pickable": any(item.can_pick for item in row_views),
        "mail_has_unsaved": mail_has_unsaved,
        "gmail_help_text": GMAIL_HELP_TEXT,
    }


def _parse_target(raw: str) -> tuple[LedgerFlow | str, UUID | None, UUID | None]:
    if raw == "":
        return LedgerFlow.EXPENSE, None, None
    if raw.startswith("c:"):
        cat_id = _parse_uuid(raw[2:])
        if cat_id is not None:
            return LedgerFlow.EXPENSE, cat_id, None
    if raw.startswith("w:"):
        wallet_id = _parse_uuid(raw[2:])
        if wallet_id is not None:
            return LedgerFlow.TRANSFER, None, wallet_id
    return "", None, None


def _first_value(post: QueryDict, key: str) -> str:
    values = post.getlist(key)
    return values[0] if values else ""


def _extract_posted_rows(
    post: QueryDict,
    *,
    before_rows: Mapping[UUID, mails.WaitingMailRow],
    errors: Mapping[UUID, tuple[str, bool]] | None = None,
) -> dict[UUID, PostedMailRow]:
    seen_ids: dict[UUID, str] = {}
    for key in post:
        if key.startswith(_STATE_PREFIX):
            raw = key.removeprefix(_STATE_PREFIX)
        elif key.startswith(_PICK_PREFIX):
            raw = key.removeprefix(_PICK_PREFIX)
        else:
            continue
        parsed = _parse_uuid(raw)
        if parsed is not None:
            seen_ids.setdefault(parsed, raw)
    if errors is not None:
        for pk in errors:
            seen_ids.setdefault(pk, str(pk))

    rows: dict[UUID, PostedMailRow] = {}
    for pk, sid in seen_ids.items():
        err_msg, is_changed = errors.get(pk, ("", False)) if errors is not None else ("", False)
        posted_state = single_value(post, f"{_STATE_PREFIX}{sid}") or ""
        prior = before_rows.get(pk)
        if prior is not None and posted_state == prior.state:
            prior_amount: str | None = _default_amount(prior)
            prior_target: str | None = _default_target(prior)
            prior_remember: bool | None = prior.remember
        else:
            prior_amount = None
            prior_target = None
            prior_remember = None
        rows[pk] = PostedMailRow(
            state=posted_state,
            picked=f"{_PICK_PREFIX}{sid}" in post,
            amount=post.get(f"amount_{sid}") if f"amount_{sid}" in post else None,
            wallet=post.get(f"wallet_{sid}") if f"wallet_{sid}" in post else None,
            target=_first_value(post, f"target_{sid}"),
            remember=bool(post.getlist(f"remember_{sid}")),
            prior_amount=prior_amount,
            prior_target=prior_target,
            prior_remember=prior_remember,
            error=err_msg,
            changed_meanwhile=is_changed,
        )
    return rows


def _extract_tail_wallets(post: QueryDict) -> dict[str, str]:
    found: dict[str, str] = {}
    for key in post:
        if key.startswith(_TAIL_WALLET_PREFIX):
            tail = key.removeprefix(_TAIL_WALLET_PREFIX)
            val = single_value(post, key)
            if val:
                found[tail] = val
    return found


def _enter_picked_row(
    post: QueryDict,
    *,
    mail_pk: UUID,
    row: mails.WaitingMailRow,
    mode: PrivacyMode,
    now: Any,
) -> LedgerEntry:
    sid = str(mail_pk)
    if len(post.getlist(f"{_PICK_PREFIX}{sid}")) != 1:
        raise services.MailChangedMeanwhile
    token = single_value(post, f"{_STATE_PREFIX}{sid}")
    raw_target = single_value(post, f"target_{sid}")
    remember_values = post.getlist(f"remember_{sid}")
    if token is None or raw_target is None or len(remember_values) > 1:
        raise services.MailChangedMeanwhile
    remember = len(remember_values) == 1

    flow, category_id, to_wallet_id = _parse_target(raw_target)
    values: dict[str, object] = {
        "flow": flow,
        "category": category_id,
        "to_wallet": to_wallet_id,
    }

    if row.wallets:
        raw_wallet = single_value(post, f"wallet_{sid}")
        if raw_wallet is None or f"amount_{sid}" in post:
            raise services.MailChangedMeanwhile
        values["wallet"] = _parse_uuid(raw_wallet) if raw_wallet else None
    elif row.wallet is not None:
        raw_amount = single_value(post, f"amount_{sid}")
        if raw_amount is None or f"wallet_{sid}" in post:
            raise services.MailChangedMeanwhile
        values["wallet"] = row.wallet.pk
        values["amount"] = raw_amount
    else:
        raise services.MailChangedMeanwhile

    return services.enter_mail(
        mail_pk,
        mode=mode,
        now=now,
        values=values,
        remember=remember,
        expected_state=token,
    )


class LedgerMailsAdminMixin(_LedgerAdminBase):
    """Adds bank mail POST endpoints on 'Cần xem lại' and the 'Thư ngân hàng' page."""

    def get_urls(self) -> list[URLPattern]:
        custom = [
            path(
                "review/mails/",
                self.admin_site.admin_view(self.review_mails_view),
                name="finance_ledger_review_mails",
            ),
            path(
                "review/mails/tail/",
                self.admin_site.admin_view(self.review_mail_tail_view),
                name="finance_ledger_review_mail_tail",
            ),
            path(
                "review/mails/<uuid:mail_id>/skip/",
                self.admin_site.admin_view(self.review_mail_skip_view),
                name="finance_ledger_review_mail_skip",
            ),
            path(
                "mail/",
                self.admin_site.admin_view(self.mail_view),
                name="finance_ledger_mail",
            ),
            path(
                "mail/<uuid:mail_id>/reopen/",
                self.admin_site.admin_view(self.mail_reopen_view),
                name="finance_ledger_mail_reopen",
            ),
        ]
        return [*custom, *super().get_urls()]

    def _respond_review_post(
        self,
        request: HttpRequest,
        *,
        mode: PrivacyMode,
        today: date,
        posted_rows: Mapping[UUID, PostedMailRow],
        tail_wallets: Mapping[str, str] | None = None,
    ) -> HttpResponse:
        remaining_ids = {row.mail.pk for row in mails.waiting_rows(mode=mode).rows}
        if posted_rows.keys() & remaining_ids:
            return self._render_review_page(
                request,
                mode=mode,
                today=today,
                mail_posted=posted_rows,
                tail_wallets=tail_wallets,
            )
        return HttpResponseRedirect(reverse("admin:finance_ledger_review"))

    def review_mails_view(self, request: HttpRequest) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            return HttpResponseRedirect(reverse("admin:finance_ledger_review"))
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not (self.has_change_permission(request) and self.has_add_permission(request)):
            raise PermissionDenied

        mode = request_mode(request)
        now = vault.clock.now()
        today = timezone.localdate(now)
        tail_wallets = _extract_tail_wallets(request.POST)
        current_list = mails.waiting_rows(mode=mode).rows
        current_by_id = {row.mail.pk: row for row in current_list}

        picked_raws = [
            key.removeprefix(_PICK_PREFIX) for key in request.POST if key.startswith(_PICK_PREFIX)
        ]
        if not picked_raws:
            messages.warning(request, NO_ROW_PICKED_MESSAGE)
            return self._respond_review_post(
                request,
                mode=mode,
                today=today,
                posted_rows=_extract_posted_rows(request.POST, before_rows=current_by_id),
                tail_wallets=tail_wallets,
            )
        parsed_by_id: dict[UUID, str] = {}
        unmatched_errors: list[str] = []
        for raw in picked_raws:
            parsed_id = _parse_uuid(raw)
            if parsed_id is None:
                unmatched_errors.append(services.MailChangedMeanwhile.public_message)
                continue
            parsed_by_id.setdefault(parsed_id, raw)

        ordered_ids = [row.mail.pk for row in current_list if row.mail.pk in parsed_by_id]
        ordered_ids.extend(pk for pk in parsed_by_id if pk not in current_by_id)

        entered_ids: list[UUID] = []
        errors: dict[UUID, tuple[str, bool]] = {}
        with transaction.atomic():
            for mail_pk in ordered_ids:
                row = current_by_id.get(mail_pk) or mails.waiting_row_for(mail_pk, mode=mode)
                if row is None:
                    unmatched_errors.append(services.MailChangedMeanwhile.public_message)
                    continue
                try:
                    with transaction.atomic():
                        entry = _enter_picked_row(
                            request.POST, mail_pk=mail_pk, row=row, mode=mode, now=now
                        )
                except services.MailChangedMeanwhile as error:
                    errors[mail_pk] = (error.public_message, True)
                except vault_reads.VaultError as error:
                    errors[mail_pk] = (error.public_message, False)
                else:
                    entered_ids.append(entry.pk)

        if entered_ids:
            notify_entries_budgets(request, entered_ids)

        remaining_ids = {row.mail.pk for row in mails.waiting_rows(mode=mode).rows}
        shown_refused_count = sum(1 for pk in errors if pk in remaining_ids)
        gone_errors = [
            msg for pk, (msg, _) in errors.items() if pk not in remaining_ids
        ] + unmatched_errors

        if entered_ids and shown_refused_count:
            messages.warning(
                request,
                f"Đã ghi {len(entered_ids)} khoản. "
                f"{shown_refused_count} dòng chưa ghi được: xem lý do ở dòng đó.",
            )
        elif entered_ids:
            messages.success(request, f"Đã ghi {len(entered_ids)} khoản.")
        elif shown_refused_count:
            messages.warning(
                request,
                f"{shown_refused_count} dòng chưa ghi được: xem lý do ở dòng đó.",
            )
        for err in dict.fromkeys(gone_errors):
            messages.warning(request, err)

        posted_rows = _extract_posted_rows(request.POST, before_rows=current_by_id, errors=errors)
        return self._respond_review_post(
            request,
            mode=mode,
            today=today,
            posted_rows=posted_rows,
            tail_wallets=tail_wallets,
        )

    def review_mail_skip_view(self, request: HttpRequest, mail_id: UUID) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            return HttpResponseRedirect(reverse("admin:finance_ledger_review"))
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        mode = request_mode(request)
        today = timezone.localdate(vault.clock.now())
        before_rows = {row.mail.pk: row for row in mails.waiting_rows(mode=mode).rows}
        token = single_value(request.POST, f"{_STATE_PREFIX}{mail_id}")
        if token is None:
            messages.warning(request, services.MailChangedMeanwhile.public_message)
        else:
            try:
                services.skip_mail(mail_id, mode=mode, expected_state=token)
            except mails.BankMailNotFound, services.MailChangedMeanwhile:
                messages.warning(request, services.MailChangedMeanwhile.public_message)
            else:
                messages.success(request, MAIL_SKIPPED_MESSAGE)

        return self._respond_review_post(
            request,
            mode=mode,
            today=today,
            posted_rows=_extract_posted_rows(request.POST, before_rows=before_rows),
            tail_wallets=_extract_tail_wallets(request.POST),
        )

    def review_mail_tail_view(self, request: HttpRequest) -> HttpResponse:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            return HttpResponseRedirect(reverse("admin:finance_ledger_review"))
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not (
            self.has_change_permission(request) and request.user.has_perm("finance.change_wallet")
        ):
            raise PermissionDenied

        mode = request_mode(request)
        now = vault.clock.now()
        today = timezone.localdate(now)
        before_rows = {row.mail.pk: row for row in mails.waiting_rows(mode=mode).rows}
        raw_tail = single_value(request.POST, "tail")
        cleaned_tail = raw_tail.strip().lower() if raw_tail else ""
        if not cleaned_tail or cleaned_tail not in mails.unknown_waiting_tails(mode=mode):
            messages.warning(request, services.MailChangedMeanwhile.public_message)
        else:
            raw_wallet = single_value(request.POST, f"{_TAIL_WALLET_PREFIX}{cleaned_tail}")
            if raw_wallet is None:
                messages.warning(request, services.MailChangedMeanwhile.public_message)
            elif raw_wallet == "":
                messages.warning(request, f"Chọn ví cho số cuối {cleaned_tail} trước.")
            else:
                wallet_id = _parse_uuid(raw_wallet)
                if wallet_id is None:
                    messages.warning(request, services.InvalidWalletValue.public_message)
                else:
                    try:
                        services.set_mail_tail(wallet_id, cleaned_tail, mode=mode, now=now)
                    except vault_reads.EntryNotFound, services.MailChangedMeanwhile:
                        messages.warning(request, services.MailChangedMeanwhile.public_message)
                    except vault_reads.VaultError as error:
                        messages.warning(request, error.public_message)
                    else:
                        messages.success(request, f"Đã lưu số cuối {cleaned_tail}.")

        return self._respond_review_post(
            request,
            mode=mode,
            today=today,
            posted_rows=_extract_posted_rows(request.POST, before_rows=before_rows),
            tail_wallets=_extract_tail_wallets(request.POST),
        )

    def _render_mail_page(
        self,
        request: HttpRequest,
        *,
        preview: services.MailPreview | None = None,
    ) -> TemplateResponse:
        mode = request_mode(request)
        now = vault.clock.now()
        conn_state = services.connection_state(now=now)
        raw_page = single_value(request.GET, "p")
        with transaction.atomic():
            skipped_page = mails.skipped_mails(mode=mode, page=raw_page)
            other = mails.other_mails(mode=mode)
            minor_units = {c.code: c.minor_units for c in selectors.currency_options(mode=mode)}

        skipped_views = tuple(
            _SkippedMailRowView(
                date_text=f"{row.day:%d/%m/%Y}",
                kind_text=row.mail.get_kind_display(),
                summary_text=row.note or row.payee_display or "—",
                amount_display=displays.mail_amount_display(
                    row.mail.amount_text, row.mail.currency_code, minor_units=minor_units
                )
                or "—",
                state=row.state,
                reopen_url=reverse("admin:finance_ledger_mail_reopen", args=[row.mail.pk]),
                gmail_url=_gmail_url(row.mail.message_id),
            )
            for row in skipped_page.rows
        )
        other_views = tuple(
            _OtherMailRowView(date_text=f"{row.day:%d/%m/%Y}", subject=row.subject) for row in other
        )
        mail_url = reverse("admin:finance_ledger_mail")
        context = {
            **self.admin_site.each_context(request),
            "title": "Thư ngân hàng",
            "mail_box": mail_box_context(
                conn_state, now=now, preview=preview, minor_units=minor_units
            ),
            "skipped": skipped_views,
            "skipped_page_num": skipped_page.page,
            "skipped_num_pages": skipped_page.num_pages,
            "skipped_prev_url": (
                f"{mail_url}?p={skipped_page.page - 1}" if skipped_page.has_previous else ""
            ),
            "skipped_next_url": (
                f"{mail_url}?p={skipped_page.page + 1}" if skipped_page.has_next else ""
            ),
            "other": other_views,
            "can_change": self.has_change_permission(request),
            "gmail_help_text": GMAIL_HELP_TEXT,
        }
        return TemplateResponse(request, "finance/ledger_mail.html", context)

    def mail_view(self, request: HttpRequest) -> HttpResponse:
        if request.method != "GET":
            return HttpResponseNotAllowed(["GET"])
        if not self.has_view_or_change_permission(request):
            raise PermissionDenied
        redirect_url = localhost_redirect_url(request)
        if redirect_url is not None:
            return HttpResponseRedirect(redirect_url)
        return self._render_mail_page(request)

    def mail_reopen_view(self, request: HttpRequest, mail_id: UUID) -> HttpResponse:
        mail_url = reverse("admin:finance_ledger_mail")
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            return HttpResponseRedirect(mail_url)
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied

        token = single_value(request.POST, STALE_CHECK_FIELD)
        if token is None:
            messages.warning(request, services.MailChangedMeanwhile.public_message)
            return HttpResponseRedirect(mail_url)
        try:
            services.reopen_mail(mail_id, mode=request_mode(request), expected_state=token)
        except mails.BankMailNotFound, services.MailChangedMeanwhile:
            messages.warning(request, services.MailChangedMeanwhile.public_message)
            return HttpResponseRedirect(mail_url)
        messages.success(request, MAIL_REOPENED_MESSAGE)
        return HttpResponseRedirect(reverse("admin:finance_ledger_review"))
