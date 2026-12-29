"""Read-only bank mail rules, deterministic sync ids/revs, estimates and waiting rows."""

from __future__ import annotations

import json
from collections import Counter
from collections.abc import Iterator, Mapping, Sequence
from dataclasses import dataclass, field
from datetime import UTC, date, datetime
from enum import StrEnum
from hashlib import sha256
from uuid import UUID

from django.core.paginator import Paginator
from django.db import transaction
from django.db.models import Q, QuerySet
from django.utils import timezone

from apps.finance import bank_mails, selectors
from apps.finance.models import (
    BankMail,
    BankMailKind,
    CategoryFlow,
    LedgerFlow,
    MailProblem,
    MailState,
    WaitingReason,
    Wallet,
)
from apps.sync import selectors as sync_selectors
from apps.vault import selectors as vault
from shared.ids import derived_id, next_rev
from shared.money import AMOUNT_LIMIT, AmountOutOfRange, InvalidAmount, parse_amount
from shared.privacy import PrivacyMode

REVIEW_PAGE_LIMIT = 100
SKIPPED_PAGE_SIZE = 100
OTHER_MAIL_LIMIT = 50
BANK_MAIL_ENTITY = "finance.bankmail"
LEDGER_ENTITY = "finance.ledgerentry"

# Fixed UUIDv7 namespace of this module for deriving deterministic BankMail primary keys.
_MAIL_ID_NAMESPACE = UUID("019b6580-0000-7000-8000-000000000001")
_EPOCH = datetime(1970, 1, 1, tzinfo=UTC)


class BankMailNotFound(vault.NotFoundError):
    """No bank mail this mode can see with this id."""


class WalletMatchKind(StrEnum):
    ONE = "one"
    NONE = "none"
    CLOSED = "closed"
    MULTIPLE = "multiple"


@dataclass(frozen=True, slots=True)
class WalletMatch:
    kind: WalletMatchKind
    wallet: Wallet | None = None
    wallets: tuple[Wallet, ...] = ()


@dataclass(frozen=True, slots=True)
class LastChoice:
    flow: LedgerFlow
    category_id: UUID | None
    to_wallet_id: UUID | None
    remember: bool


@dataclass(frozen=True, slots=True)
class MailConflicts:
    """Open conflict ids that stop a mail or its transaction from teaching."""

    mail_ids: frozenset[UUID]
    entry_ids: frozenset[UUID]


@dataclass(frozen=True, slots=True)
class WaitingMailRow:
    mail: BankMail
    day: date
    payee_display: str = field(repr=False)
    note: str = field(repr=False)
    wallet: Wallet | None
    wallets: tuple[Wallet, ...]
    target: LastChoice | None
    amount: int | None = field(repr=False)
    is_foreign: bool
    remember: bool
    reason: WaitingReason | None
    announced_before: date | None
    state: str


@dataclass(frozen=True, slots=True)
class WaitingMailList:
    rows: tuple[WaitingMailRow, ...]
    total: int


@dataclass(frozen=True, slots=True)
class SkippedMailRow:
    mail: BankMail
    day: date
    payee_display: str = field(repr=False)
    note: str = field(repr=False)
    state: str


@dataclass(frozen=True, slots=True)
class SkippedMailPage:
    rows: tuple[SkippedMailRow, ...]
    total: int
    page: int
    num_pages: int
    has_previous: bool
    has_next: bool


@dataclass(frozen=True, slots=True)
class OtherMailRow:
    mail: BankMail
    day: date
    subject: str = field(repr=False)


def parse_mail_tails(text: str) -> tuple[str, ...]:
    """Return the normalized tail tokens stored on a wallet."""
    if not text.strip():
        return ()
    return tuple(part.strip().lower() for part in text.split(",") if part.strip())


def mail_id(message_id: str) -> UUID:
    """Deterministic UUIDv7 for a Gmail message id."""
    return next_rev(_MAIL_ID_NAMESPACE, f"mail:{message_id}")


def _iso_utc(moment: datetime | None) -> str:
    return "" if moment is None else moment.astimezone(UTC).isoformat()


def initial_mail_rev(mail: BankMail) -> UUID:
    """Deterministic first rev of a BankMail from every field read from the mail."""
    payload = json.dumps(
        [
            str(mail.kind),
            mail.message_id,
            mail.mailbox,
            _iso_utc(mail.sent_at),
            _iso_utc(mail.occurred_at),
            mail.amount_text,
            mail.currency_code,
            mail.payee,
            mail.content,
            mail.reference,
            mail.tail,
            mail.paid_from,
            mail.subject,
            str(mail.problem),
            str(mail.state),
            mail.round,
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return next_rev(mail.pk, payload)


def mail_rev(base: UUID, *, state: MailState | str, round: int) -> UUID:
    """Deterministic rev for a mail state/round transition from the previous rev."""
    return next_rev(base, f"{state}:{round}")


def entry_id(mail: BankMail) -> UUID:
    """Deterministic UUIDv7 for a mail's transaction: timestamp from the earlier of
    `occurred_at` and `sent_at`, lower bits from `message_id` and `round`."""
    at = min(mail.occurred_at, mail.sent_at) if mail.occurred_at is not None else mail.sent_at
    at_utc = at.astimezone(UTC)
    if at_utc < _EPOCH:
        at_utc = _EPOCH
    return derived_id(at_utc, f"mail-entry:{mail.message_id}:{mail.round}")


def _id_text(value: object) -> str:
    if value is None:
        return ""
    if isinstance(value, UUID):
        return str(value)
    pk = getattr(value, "pk", None)
    return str(pk) if pk is not None else str(value)


def entry_rev(entry_uuid: UUID, values: Mapping[str, object]) -> UUID:
    """Deterministic rev for a mail transaction from its checked values."""
    occurred = values["occurred_on"]
    day_text = occurred.isoformat() if isinstance(occurred, date) else str(occurred)
    amount = values["amount"]
    to_amount = values.get("to_amount")
    payload = json.dumps(
        [
            str(values["flow"]),
            _id_text(values["wallet"]),
            int(amount) if isinstance(amount, int) else amount,
            _id_text(values.get("category")),
            _id_text(values.get("to_wallet")),
            int(to_amount) if isinstance(to_amount, int) else None,
            day_text,
            str(values.get("note", "")),
            _id_text(values.get("mail")),
            bool(values.get("remember", False)),
        ],
        separators=(",", ":"),
        ensure_ascii=False,
    )
    return next_rev(entry_uuid, payload)


def mail_day(mail: BankMail) -> date:
    """Vietnam local date of the payment, or of sending when not read."""
    moment = mail.occurred_at if mail.occurred_at is not None else mail.sent_at
    return timezone.localdate(moment)


def get_mail(mail_pk: UUID, *, mode: PrivacyMode) -> BankMail:
    mail = selectors.bank_mail_rows(mode=mode).filter(pk=mail_pk).first()
    if mail is None:
        raise BankMailNotFound
    return mail


def settled_mail_state(mail: BankMail) -> str:
    """Stale-state token for reopening a settled mail."""
    return vault.record_token((mail,))


def open_mail_conflicts() -> MailConflicts:
    """Open conflicts on bank mails or ledger entries, including incoming clash `mail_id`s."""
    return MailConflicts(
        mail_ids=frozenset(
            sync_selectors.records_in_conflict(BANK_MAIL_ENTITY)
            | sync_selectors.incoming_conflict_links(LEDGER_ENTITY, "mail_id")
        ),
        entry_ids=frozenset(sync_selectors.records_in_conflict(LEDGER_ENTITY)),
    )


def _row_state(
    mail: BankMail,
    *,
    match: WalletMatch,
    row_wallets: tuple[Wallet, ...],
    prior: BankMail | None,
) -> str:
    """Token of mail id & rev, wallet found (or wallet list), and prior notice — never of
    last_choice, tick or estimate, so three rows of one new shop submitted together all succeed."""
    payload = [
        str(mail.pk),
        str(mail.rev),
        match.kind.value,
        str(match.wallet.pk) if match.wallet is not None else "",
        [str(w.pk) for w in row_wallets],
        str(prior.pk) if prior is not None else "",
    ]
    return sha256(json.dumps(payload, separators=(",", ":")).encode("utf-8")).hexdigest()


def _teaches(
    *,
    mail_pk: UUID,
    kind: BankMailKind | str,
    payee: str,
    problem: MailProblem | str,
    entry_pk: UUID | None,
    entry_flow: LedgerFlow | str | None,
    conflicts: MailConflicts,
) -> bool:
    """Single teaching rule shared by `last_choice` and foreign-amount estimates."""
    if problem != MailProblem.NONE:
        return False
    if entry_pk is None or entry_flow == LedgerFlow.INCOME:
        return False
    if mail_pk in conflicts.mail_ids or entry_pk in conflicts.entry_ids:
        return False
    return not bank_mails.is_momo_transfer(kind, payee)


def last_choice(mail: BankMail, *, mode: PrivacyMode) -> LastChoice | None:
    """Return the current flow/category/receiving-wallet and `remember` of the newest settled
    or entered mail of the same kind and payee; None when none exists or that newest mail does
    not teach."""
    if not mail.payee or bank_mails.is_momo_transfer(mail.kind, mail.payee):
        return None
    return _preloaded_choices((mail,), mode=mode).get((mail.kind, bank_mails.payee_key(mail.payee)))


def wallet_for(
    mail: BankMail,
    *,
    mode: PrivacyMode,
    wallets: Sequence[Wallet] | None = None,
) -> WalletMatch:
    """Resolve `mail.tail` against live wallets (counting closed wallets in collisions)."""
    if not mail.tail:
        return WalletMatch(WalletMatchKind.NONE)
    all_wallets = list(wallets) if wallets is not None else selectors.list_wallets(mode=mode)
    matched = [w for w in all_wallets if mail.tail in parse_mail_tails(w.mail_tails)]
    if not matched:
        return WalletMatch(WalletMatchKind.NONE)
    open_matched = [w for w in matched if not w.closed]
    if not open_matched:
        return WalletMatch(WalletMatchKind.CLOSED)
    if len(matched) > 1:
        return WalletMatch(WalletMatchKind.MULTIPLE, wallets=tuple(open_matched))
    return WalletMatch(WalletMatchKind.ONE, wallet=open_matched[0])


def _parse_positive_amount(text: str, *, minor_units: int) -> int | None:
    try:
        value = parse_amount(text, minor_units=minor_units)
    except InvalidAmount, AmountOutOfRange:
        return None
    return value if value > 0 else None


def _round_estimate(foreign: int, *, paid: int, foreign_then: int) -> int | None:
    numerator = foreign * paid
    estimated = (2 * numerator + foreign_then) // (2 * foreign_then)
    return estimated if 0 < estimated < AMOUNT_LIMIT else None


def _same_payment_notices(
    mail: BankMail,
    *,
    mode: PrivacyMode,
    wallets: Sequence[Wallet] | None = None,
) -> Iterator[tuple[BankMail, bool]]:
    """Yield `(other_mail, has_entry)` for every other notice of the same payment across the
    three spec cases, oldest first within each case."""
    base_qs = (
        selectors.bank_mail_rows(mode=mode)
        .exclude(pk=mail.pk)
        .exclude(state=MailState.OTHER)
        .order_by("sent_at", "pk")
    )

    # Case 1: same kind and same non-empty reference.
    if mail.reference:
        same_ref = list(base_qs.filter(kind=mail.kind, reference=mail.reference))
        if same_ref:
            entered_ids = selectors.mail_ids_with_entries([m.pk for m in same_ref])
            for other in same_ref:
                yield other, other.pk in entered_ids

    # Case 2: MB card mail with same card, time to the second, amount and payee.
    if (
        mail.kind == BankMailKind.MB_CARD
        and mail.tail
        and mail.occurred_at is not None
        and mail.amount_text
        and mail.currency_code
        and mail.payee
    ):
        same_card = list(
            base_qs.filter(
                kind=BankMailKind.MB_CARD,
                tail=mail.tail,
                occurred_at=mail.occurred_at,
                amount_text=mail.amount_text,
                currency_code=mail.currency_code,
            )
        )
        if same_card:
            target_key = bank_mails.payee_key(mail.payee)
            matched_card = [
                other for other in same_card if bank_mails.payee_key(other.payee) == target_key
            ]
            if matched_card:
                entered_ids = selectors.mail_ids_with_entries([m.pk for m in matched_card])
                for other in matched_card:
                    yield other, other.pk in entered_ids

    # Case 3: MB mail of the same day, amount and wallet as an entered MoMo "paid from elsewhere".
    if (
        mail.kind in (BankMailKind.MB_TRANSFER, BankMailKind.MB_CARD)
        and mail.occurred_at is not None
        and mail.amount_text
        and mail.currency_code
        and mail.tail
    ):
        all_wallets = list(wallets) if wallets is not None else selectors.list_wallets(mode=mode)
        matched_wallets = [w for w in all_wallets if mail.tail in parse_mail_tails(w.mail_tails)]
        if len(matched_wallets) == 1 and matched_wallets[0].currency.code == mail.currency_code:
            target_wallet = matched_wallets[0]
            mail_amount = _parse_positive_amount(
                mail.amount_text, minor_units=target_wallet.currency.minor_units
            )
            if mail_amount is not None:
                day = timezone.localdate(mail.occurred_at)
                momo_entry = (
                    selectors.ledger_rows(mode=mode)
                    .filter(
                        wallet_id=target_wallet.pk,
                        occurred_on=day,
                        amount=mail_amount,
                        mail__kind=BankMailKind.MOMO,
                        mail__tail="",
                    )
                    .exclude(mail__paid_from="")
                    .exclude(flow=LedgerFlow.INCOME)
                    .exclude(mail_id=mail.pk)
                    .order_by("mail__sent_at", "mail_id")
                    .first()
                )
                if momo_entry is not None and momo_entry.mail is not None:
                    yield momo_entry.mail, True


def announced_before(
    mail: BankMail,
    *,
    mode: PrivacyMode,
    wallets: Sequence[Wallet] | None = None,
) -> BankMail | None:
    """Return another notice of the same payment that is earlier or already has a transaction."""
    for other, has_entry in _same_payment_notices(mail, mode=mode, wallets=wallets):
        if has_entry or (other.sent_at, other.pk) < (mail.sent_at, mail.pk):
            return other
    return None


def has_handled_notice(
    mail: BankMail,
    *,
    mode: PrivacyMode,
    wallets: Sequence[Wallet] | None = None,
) -> bool:
    """Whether another notice of the same payment is earlier, entered, or no longer waiting:
    stops auto-entering in `take_mails`."""
    return any(
        has_entry
        or other.state != MailState.WAITING
        or (other.sent_at, other.pk) < (mail.sent_at, mail.pk)
        for other, has_entry in _same_payment_notices(mail, mode=mode, wallets=wallets)
    )


def _is_momo_other_source(mail: BankMail) -> bool:
    return mail.kind == BankMailKind.MOMO and mail.tail == "" and mail.paid_from != ""


def _row_wallet_match(
    mail: BankMail,
    *,
    mode: PrivacyMode,
    all_wallets: Sequence[Wallet],
    open_wallets: tuple[Wallet, ...],
) -> tuple[WalletMatch, tuple[Wallet, ...]]:
    match = wallet_for(mail, mode=mode, wallets=all_wallets)
    if _is_momo_other_source(mail):
        return match, open_wallets
    if match.kind is WalletMatchKind.MULTIPLE:
        return match, match.wallets
    return match, ()


def _valid_row_target(
    choice: LastChoice | None,
    *,
    wallet: Wallet | None,
    open_wallet_by_id: Mapping[UUID, Wallet],
    expense_category_ids: frozenset[UUID],
) -> LastChoice | None:
    if choice is None:
        return None
    if choice.flow is LedgerFlow.EXPENSE:
        return choice if choice.category_id in expense_category_ids else None
    if choice.flow is LedgerFlow.TRANSFER:
        if choice.to_wallet_id is None:
            return None
        dest = open_wallet_by_id.get(choice.to_wallet_id)
        if dest is None:
            return None
        if wallet is not None and (dest.pk == wallet.pk or dest.currency_id != wallet.currency_id):
            return None
    return choice


def can_teach(mail: BankMail) -> bool:
    """Whether entering this mail may remember its choice for future mails."""
    return mail.problem == MailProblem.NONE and not bank_mails.is_momo_transfer(
        mail.kind, mail.payee
    )


def _default_remember(mail: BankMail, *, choice: LastChoice | None) -> bool:
    if not can_teach(mail):
        return False
    if choice is not None:
        return choice.remember
    return mail.kind in (BankMailKind.MB_CARD, BankMailKind.MOMO)


def _waiting_reason(
    mail: BankMail,
    *,
    day: date,
    prior: BankMail | None,
    match: WalletMatch,
    is_foreign: bool,
) -> WaitingReason | None:
    if mail.problem == MailProblem.CHECK_FAILED:
        return WaitingReason.CHECK_FAILED
    if mail.problem == MailProblem.NOT_READ:
        return WaitingReason.NOT_READ
    if prior is not None:
        return WaitingReason.ANNOUNCED_BEFORE
    if _is_momo_other_source(mail):
        return WaitingReason.MOMO_OTHER_SOURCE
    if mail.tail:
        if match.kind is WalletMatchKind.NONE:
            return WaitingReason.UNKNOWN_TAIL
        if match.kind is WalletMatchKind.MULTIPLE:
            return WaitingReason.SHARED_TAIL
        if match.kind is WalletMatchKind.CLOSED:
            return WaitingReason.CLOSED_WALLET
    if match.wallet is not None and day < match.wallet.opened_on:
        return WaitingReason.BEFORE_WALLET_START
    if is_foreign:
        return WaitingReason.FOREIGN_AMOUNT
    return None


def _preloaded_choices(
    shown: Sequence[BankMail],
    *,
    mode: PrivacyMode,
    conflicts: MailConflicts | None = None,
) -> dict[tuple[str, str], LastChoice]:
    needed_keys = {
        (mail.kind, bank_mails.payee_key(mail.payee))
        for mail in shown
        if mail.payee and not bank_mails.is_momo_transfer(mail.kind, mail.payee)
    }
    if not needed_keys:
        return {}
    excluded_ids = {mail.pk for mail in shown}
    needed_kinds = {kind for kind, _ in needed_keys}
    newest_by_key: dict[tuple[str, str], tuple[UUID, str, str]] = {}
    for pk, kind, payee, problem in (
        selectors.bank_mail_rows(mode=mode)
        .filter(Q(state=MailState.SETTLED) | Q(entry__isnull=False), kind__in=needed_kinds)
        .exclude(payee="")
        .order_by("-sent_at", "-pk")
        .values_list("pk", "kind", "payee", "problem")
        .iterator()
    ):
        if pk in excluded_ids:
            continue
        key = (kind, bank_mails.payee_key(payee))
        if key in needed_keys and key not in newest_by_key:
            newest_by_key[key] = (pk, payee, problem)
            if len(newest_by_key) == len(needed_keys):
                break
    entry_mail_ids = [
        pk for pk, _, problem in newest_by_key.values() if problem == MailProblem.NONE
    ]
    if not entry_mail_ids:
        return {}
    entries_by_mail: dict[UUID, tuple[UUID, str, UUID | None, UUID | None, bool]] = {}
    for entry_pk, entry_mail_id, flow, cat_id, to_wallet_id, remember in (
        selectors.ledger_rows(mode=mode)
        .filter(mail_id__in=entry_mail_ids)
        .values_list("pk", "mail_id", "flow", "category_id", "to_wallet_id", "remember")
    ):
        if entry_mail_id is not None:
            entries_by_mail[entry_mail_id] = (entry_pk, flow, cat_id, to_wallet_id, remember)
    if not entries_by_mail:
        return {}

    open_conflicts = open_mail_conflicts() if conflicts is None else conflicts
    choices: dict[tuple[str, str], LastChoice] = {}
    for key, (pk, payee, problem) in newest_by_key.items():
        entry_row = entries_by_mail.get(pk)
        if entry_row is None:
            continue
        found_entry_pk, found_flow, found_cat_id, found_to_wallet_id, found_remember = entry_row
        if _teaches(
            mail_pk=pk,
            kind=key[0],
            payee=payee,
            problem=problem,
            entry_pk=found_entry_pk,
            entry_flow=found_flow,
            conflicts=open_conflicts,
        ):
            choices[key] = LastChoice(
                flow=LedgerFlow(found_flow),
                category_id=found_cat_id,
                to_wallet_id=found_to_wallet_id,
                remember=found_remember,
            )
    return choices


def _preloaded_rates(
    prepared: Sequence[tuple[BankMail, WalletMatch, tuple[Wallet, ...], bool]],
    *,
    mode: PrivacyMode,
    minor_units: Mapping[str, int],
    conflicts: MailConflicts,
) -> dict[tuple[str, str, str, UUID], tuple[int, int]]:
    needed: set[tuple[str, str, str, UUID]] = set()
    for mail, match, _, is_foreign in prepared:
        if (
            is_foreign
            and match.wallet is not None
            and mail.payee
            and mail.amount_text
            and mail.currency_code in minor_units
        ):
            needed.add(
                (
                    mail.kind,
                    bank_mails.payee_key(mail.payee),
                    mail.currency_code,
                    match.wallet.currency_id,
                )
            )
    if not needed:
        return {}
    rates: dict[tuple[str, str, str, UUID], tuple[int, int]] = {}
    rows = (
        selectors.ledger_rows(mode=mode)
        .filter(
            mail__isnull=False,
            mail__problem=MailProblem.NONE,
            mail__kind__in={item[0] for item in needed},
            mail__currency_code__in={item[2] for item in needed},
            wallet__currency_id__in={item[3] for item in needed},
        )
        .exclude(flow=LedgerFlow.INCOME)
        .order_by("-mail__sent_at", "-mail_id")
        .values_list(
            "pk",
            "mail_id",
            "mail__kind",
            "mail__payee",
            "mail__currency_code",
            "mail__amount_text",
            "wallet__currency_id",
            "flow",
            "amount",
        )
        .iterator()
    )
    for (
        entry_pk,
        prior_mail_id,
        kind,
        payee,
        curr_code,
        amount_text,
        wallet_curr_id,
        flow,
        paid,
    ) in rows:
        if prior_mail_id is None or not amount_text:
            continue
        key = (kind, bank_mails.payee_key(payee), curr_code, wallet_curr_id)
        if key not in needed or key in rates:
            continue
        if not _teaches(
            mail_pk=prior_mail_id,
            kind=kind,
            payee=payee,
            problem=MailProblem.NONE,
            entry_pk=entry_pk,
            entry_flow=flow,
            conflicts=conflicts,
        ):
            continue
        foreign_then = _parse_positive_amount(amount_text, minor_units=minor_units[curr_code])
        if foreign_then is None:
            continue
        rates[key] = (paid, foreign_then)
        if len(rates) == len(needed):
            break
    return rates


def _build_waiting_rows(
    shown: Sequence[BankMail], *, mode: PrivacyMode
) -> tuple[WaitingMailRow, ...]:
    if not shown:
        return ()
    all_wallets = selectors.list_wallets(mode=mode)
    open_wallets = tuple(w for w in all_wallets if not w.closed)
    open_by_id = {w.pk: w for w in open_wallets}
    expense_category_ids = frozenset(
        selectors.category_rows().filter(flow=CategoryFlow.EXPENSE).values_list("pk", flat=True)
    )
    minor_units = {c.code: c.minor_units for c in selectors.currency_options(mode=mode)}
    conflicts = open_mail_conflicts()

    prepared: list[tuple[BankMail, WalletMatch, tuple[Wallet, ...], bool]] = []
    for mail in shown:
        match, row_wallets = _row_wallet_match(
            mail, mode=mode, all_wallets=all_wallets, open_wallets=open_wallets
        )
        is_foreign = (
            match.wallet is not None
            and mail.currency_code != ""
            and mail.currency_code != match.wallet.currency.code
        )
        prepared.append((mail, match, row_wallets, is_foreign))

    choices_by_key = _preloaded_choices(shown, mode=mode, conflicts=conflicts)
    rates_by_key = _preloaded_rates(
        prepared, mode=mode, minor_units=minor_units, conflicts=conflicts
    )

    built: list[WaitingMailRow] = []
    for mail, match, row_wallets, is_foreign in prepared:
        day = mail_day(mail)
        row_wallet = match.wallet
        prior = announced_before(mail, mode=mode, wallets=all_wallets)
        amount: int | None = None
        if row_wallet is not None and mail.amount_text:
            if is_foreign:
                foreign_units = minor_units.get(mail.currency_code)
                rate = (
                    rates_by_key.get(
                        (
                            mail.kind,
                            bank_mails.payee_key(mail.payee),
                            mail.currency_code,
                            row_wallet.currency_id,
                        )
                    )
                    if mail.payee
                    else None
                )
                if foreign_units is not None and rate is not None:
                    foreign = _parse_positive_amount(mail.amount_text, minor_units=foreign_units)
                    if foreign is not None:
                        amount = _round_estimate(foreign, paid=rate[0], foreign_then=rate[1])
            elif mail.currency_code == row_wallet.currency.code:
                amount = _parse_positive_amount(
                    mail.amount_text, minor_units=row_wallet.currency.minor_units
                )

        choice = (
            choices_by_key.get((mail.kind, bank_mails.payee_key(mail.payee)))
            if mail.payee
            else None
        )
        target = _valid_row_target(
            choice,
            wallet=row_wallet,
            open_wallet_by_id=open_by_id,
            expense_category_ids=expense_category_ids,
        )
        reason = _waiting_reason(mail, day=day, prior=prior, match=match, is_foreign=is_foreign)
        built.append(
            WaitingMailRow(
                mail=mail,
                day=day,
                payee_display=bank_mails.payee_name(mail.kind, mail.payee),
                note=bank_mails.mail_note(mail.kind, mail.payee, mail.content),
                wallet=row_wallet,
                wallets=row_wallets,
                target=target,
                amount=amount,
                is_foreign=is_foreign,
                remember=_default_remember(mail, choice=choice),
                reason=reason,
                announced_before=mail_day(prior) if prior is not None else None,
                state=_row_state(mail, match=match, row_wallets=row_wallets, prior=prior),
            )
        )
    return tuple(built)


def _waiting_queryset(*, mode: PrivacyMode) -> QuerySet[BankMail]:
    return (
        selectors.bank_mail_rows(mode=mode)
        .filter(state=MailState.WAITING, entry__isnull=True)
        .order_by("sent_at", "pk")
    )


def waiting_rows(*, mode: PrivacyMode) -> WaitingMailList:
    """Waiting bank mails with no transaction, oldest first (at most REVIEW_PAGE_LIMIT)."""
    with transaction.atomic():
        all_waiting = list(_waiting_queryset(mode=mode))
        total = len(all_waiting)
        if not all_waiting:
            return WaitingMailList(rows=(), total=0)
        rows = _build_waiting_rows(all_waiting[:REVIEW_PAGE_LIMIT], mode=mode)
    return WaitingMailList(rows=rows, total=total)


def waiting_row_state(mail_pk: UUID, *, mode: PrivacyMode) -> str | None:
    """Work out only the wallet match and earlier notice needed for the row's stale token."""
    with transaction.atomic():
        mail = _waiting_queryset(mode=mode).filter(pk=mail_pk).first()
        if mail is None:
            return None
        all_wallets = selectors.list_wallets(mode=mode)
        open_wallets = tuple(w for w in all_wallets if not w.closed)
        match, row_wallets = _row_wallet_match(
            mail, mode=mode, all_wallets=all_wallets, open_wallets=open_wallets
        )
        prior = announced_before(mail, mode=mode, wallets=all_wallets)
        return _row_state(mail, match=match, row_wallets=row_wallets, prior=prior)


def unknown_waiting_tails(*, mode: PrivacyMode) -> dict[str, BankMailKind]:
    """Tails seen on waiting `problem=NONE` mails that no live wallet (open or closed) has yet."""
    with transaction.atomic():
        all_wallets = selectors.list_wallets(mode=mode)
        known_tails = {
            tail for wallet in all_wallets for tail in parse_mail_tails(wallet.mail_tails)
        }
        unknown: dict[str, BankMailKind] = {}
        for tail, kind in (
            _waiting_queryset(mode=mode)
            .filter(problem=MailProblem.NONE)
            .exclude(tail="")
            .values_list("tail", "kind")
        ):
            if tail not in known_tails and tail not in unknown:
                unknown[tail] = BankMailKind(kind)
    return unknown


def count_waiting_mails(*, mode: PrivacyMode) -> int:
    return int(_waiting_queryset(mode=mode).count())


def waiting_row_for(mail_pk: UUID, *, mode: PrivacyMode) -> WaitingMailRow | None:
    """Build one waiting mail row for 'Sửa rồi ghi', or None when settled or missing."""
    with transaction.atomic():
        mail = _waiting_queryset(mode=mode).filter(pk=mail_pk).first()
        if mail is None:
            return None
        return _build_waiting_rows((mail,), mode=mode)[0]


def skipped_mails(*, mode: PrivacyMode, page: int | str | None = 1) -> SkippedMailPage:
    """All settled mails without a transaction, newest first, paginated 100 per page."""
    qs = (
        selectors.bank_mail_rows(mode=mode)
        .filter(state=MailState.SETTLED, entry__isnull=True)
        .order_by("-sent_at", "-pk")
    )
    paginator = Paginator(qs, SKIPPED_PAGE_SIZE)
    try:
        parsed_page = int(page) if page is not None else 1
    except TypeError, ValueError:
        parsed_page = 1
    clamped = max(1, min(parsed_page, paginator.num_pages))
    page_obj = paginator.page(clamped)
    rows = tuple(
        SkippedMailRow(
            mail=mail,
            day=mail_day(mail),
            payee_display=bank_mails.payee_name(mail.kind, mail.payee),
            note=bank_mails.mail_note(mail.kind, mail.payee, mail.content),
            state=settled_mail_state(mail),
        )
        for mail in page_obj.object_list
    )
    return SkippedMailPage(
        rows=rows,
        total=paginator.count,
        page=page_obj.number,
        num_pages=paginator.num_pages,
        has_previous=page_obj.has_previous(),
        has_next=page_obj.has_next(),
    )


def other_mails(*, mode: PrivacyMode) -> tuple[OtherMailRow, ...]:
    """Newest 50 non-transaction ('Thư khác') mails."""
    rows = (
        selectors.bank_mail_rows(mode=mode)
        .filter(state=MailState.OTHER)
        .order_by("-sent_at", "-pk")[:OTHER_MAIL_LIMIT]
    )
    return tuple(
        OtherMailRow(
            mail=mail,
            day=mail_day(mail),
            subject=mail.subject,
        )
        for mail in rows
    )


def waiting_by_wallet(*, mode: PrivacyMode) -> dict[UUID, int]:
    """Number of waiting mails uniquely matched to each open wallet."""
    with transaction.atomic():
        waiting = list(_waiting_queryset(mode=mode))
        if not waiting:
            return {}
        all_wallets = selectors.list_wallets(mode=mode)
    counts: Counter[UUID] = Counter()
    for mail in waiting:
        match = wallet_for(mail, mode=mode, wallets=all_wallets)
        if match.wallet is not None:
            counts[match.wallet.pk] += 1
    return dict(counts)
