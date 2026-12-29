"""Gmail sign-in, mailbox verification, reading window, preview and connection state."""

from __future__ import annotations

import base64
import calendar
import hmac
import logging
import secrets
import threading
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime, timedelta
from hashlib import sha256
from itertools import batched
from urllib.parse import urlsplit

from django.db import transaction
from django.utils import timezone
from django.views.decorators.debug import sensitive_variables

from apps.finance import adapters, bank_mails, selectors
from apps.finance.adapters import (
    GMAIL_READONLY_SCOPE,
    ApiOff,
    ClientGone,
    GmailError,
    GmailKeyError,
    KeyRefused,
    NoAnswer,
    NotFound,
    OAuthClient,
    RawMail,
    StoredGmailKey,
)
from apps.finance.models import MAIL_READING_ID, MailReading, MailReadingProblem
from apps.finance.services.mails import InvalidMailValue, take_mails
from apps.vault import services as vault
from shared.privacy import PrivacyMode

logger = logging.getLogger(__name__)

SIGN_IN_LIFETIME = timedelta(minutes=10)
MAX_MAILS_PER_RUN = 200
MAIL_BATCH_SIZE = 10
PREVIEW_LIMIT = 20
FAILING_ALERT_AFTER = timedelta(days=3)


class NotConnected(GmailError):
    public_message = "Chưa kết nối với Gmail."


class NoReadFromDate(GmailError):
    public_message = "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."


class MailReadBusy(GmailError):
    public_message = "Đang đọc thư, đợi một chút."


class SignInRefused(GmailError):
    public_message = (
        "Chưa kết nối: bạn chưa cho phép hoặc trang đã hết hạn. Bấm “Kết nối với Gmail” lần nữa."
    )


class SignInNoAnswer(GmailError):
    public_message = "Không kết nối được với Gmail. Thử lại sau vài phút."


class WrongMailbox(GmailError):
    public_message = (
        "Đây là hộp thư khác với hộp thư đang dùng: đăng nhập đúng Gmail nhận thư ngân hàng."
    )


class InvalidReadFromDate(GmailError):
    public_message = "Chọn một ngày trong 12 tháng gần đây, không sau hôm nay."


class InvalidClientValue(GmailError):
    public_message = "File này không phải file chìa khóa “Desktop app” tải từ Google."


class MailReadUnexpected(GmailError):
    public_message = str(MailReadingProblem.UNEXPECTED.label)


_PREVIEW_PROBLEMS = frozenset(
    {
        MailReadingProblem.KEY_REFUSED,
        MailReadingProblem.CLIENT_GONE,
        MailReadingProblem.API_OFF,
        MailReadingProblem.WRONG_MAILBOX,
    }
)


@dataclass(frozen=True, slots=True)
class _SignInAttempt:
    session_key: str = field(repr=False)
    state: str = field(repr=False)
    verifier: str = field(repr=False)
    redirect: str
    client: OAuthClient = field(repr=False)
    started_at: datetime


@dataclass(frozen=True, slots=True)
class SignInResult:
    address: str = field(repr=False)
    problem: MailReadingProblem


@dataclass(frozen=True, slots=True)
class ReadResult:
    entered: int
    waiting: int
    has_more: bool
    stopped: bool = False

    def message(self) -> str:
        if self.stopped:
            return NotConnected.public_message
        if self.entered == 0 and self.waiting == 0:
            base = "Không có thư mới."
        else:
            base = f"Đã đọc thư: tự ghi {self.entered} khoản, {self.waiting} khoản chờ xem lại."
        if self.has_more:
            return f"{base} Còn thư chưa đọc, app đọc tiếp sau 15 phút."
        return base


@dataclass(frozen=True, slots=True)
class PreviewMail:
    message_id: str
    sent_at: datetime
    day: date
    read: bank_mails.ReadMail


@dataclass(frozen=True, slots=True)
class MailPreview:
    address: str = field(repr=False)
    mails: tuple[PreviewMail, ...]


@dataclass(frozen=True, slots=True)
class ConnectionState:
    connected: bool
    has_client: bool
    needs_day: bool
    address: str = field(repr=False)
    read_from: date | None
    last_ok_at: datetime | None
    problem: MailReadingProblem
    page_message: str
    home_message: str


_attempt_lock = threading.Lock()
_attempt: _SignInAttempt | None = None
_read_lock = threading.Lock()
_key_lock = threading.Lock()
_disconnect_generation = 0


def _clear_sign_in_attempt() -> None:
    """Clear any pending in-memory sign-in attempt (used by disconnect and test cleanup)."""
    global _attempt
    with _attempt_lock:
        _attempt = None


@sensitive_variables()
def _same_secret(left: str, right: str) -> bool:
    return bool(left) and hmac.compare_digest(left.encode("utf-8"), right.encode("utf-8"))


def mailbox_of(address: str) -> str:
    """SHA-256 hex of a Gmail address, stripped and lower case; the single place."""
    cleaned = address.strip().lower()
    if not cleaned:
        raise InvalidMailValue
    return sha256(cleaned.encode("utf-8")).hexdigest()


def is_right_mailbox(address: str) -> bool:
    """Whether `address` matches a mailbox of the non-'Thư khác' mails here (or none exist)."""
    cleaned = address.strip().lower()
    if not cleaned:
        return False
    known = selectors.known_mailboxes(mode=PrivacyMode.PUBLIC)
    if not known:
        return True
    return mailbox_of(cleaned) in known


def _checked_redirect(redirect: str) -> str:
    parsed = urlsplit(redirect)
    if (
        parsed.scheme != "http"
        or parsed.hostname != "127.0.0.1"
        or parsed.username
        or parsed.password
        or parsed.query
        or parsed.fragment
    ):
        raise SignInRefused
    return redirect


@sensitive_variables()
def _checked_client(client: OAuthClient) -> OAuthClient:
    client_id = client.client_id.strip()
    client_secret = client.client_secret.strip()
    if not client_id or not client_secret:
        raise InvalidClientValue
    return OAuthClient(client_id=client_id, client_secret=client_secret)


@sensitive_variables()
def _pkce_challenge(verifier: str) -> str:
    digest = sha256(verifier.encode("ascii")).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def _get_or_create_reading() -> MailReading:
    row, _ = MailReading.objects.get_or_create(pk=MAIL_READING_ID)
    return row


def _problem_for(error: GmailError) -> MailReadingProblem:
    if isinstance(error, KeyRefused):
        return MailReadingProblem.KEY_REFUSED
    if isinstance(error, ClientGone):
        return MailReadingProblem.CLIENT_GONE
    if isinstance(error, ApiOff):
        return MailReadingProblem.API_OFF
    if isinstance(error, WrongMailbox):
        return MailReadingProblem.WRONG_MAILBOX
    if isinstance(error, GmailKeyError):
        return MailReadingProblem.KEY_STORE
    return MailReadingProblem.NO_ANSWER


def _record_failure(problem: MailReadingProblem, *, now: datetime) -> None:
    with transaction.atomic():
        row = _get_or_create_reading()
        row.problem = problem
        if row.failing_since is None or row.failing_since > now:
            row.failing_since = now
        row.save(update_fields=["problem", "failing_since"])


def _record_key_store_failure(*, now: datetime) -> None:
    """Record a key store refusal only on a machine with an active connection row."""
    with transaction.atomic():
        row = MailReading.objects.first()
        if row is None or row.connected_at is None:
            return
        row.problem = MailReadingProblem.KEY_STORE
        if row.failing_since is None or row.failing_since > now:
            row.failing_since = now
        row.save(update_fields=["problem", "failing_since"])


def _record_unexpected_failure(*, now: datetime) -> None:
    try:
        _record_failure(MailReadingProblem.UNEXPECTED, now=now)
    except Exception:
        logger.warning("gmail reading could not record unexpected failure")


def _record_success(*, now: datetime, complete: bool, mailbox: str) -> None:
    with transaction.atomic():
        row = _get_or_create_reading()
        row.last_ok_at = now
        row.failing_since = None
        row.problem = MailReadingProblem.NONE
        fields = ["last_ok_at", "failing_since", "problem"]
        if row.connected_at is None:
            row.connected_at = now
            fields.append("connected_at")
        if complete:
            row.complete_at = now
            row.complete_mailbox = mailbox
            fields.extend(("complete_at", "complete_mailbox"))
        row.save(update_fields=fields)


@sensitive_variables()
def _still_holds_token(refresh_token: str) -> bool:
    current = adapters.gmail_keys().get()
    return (
        current is not None
        and bool(current.refresh_token)
        and _same_secret(current.refresh_token, refresh_token)
    )


def twelve_months_before(today: date) -> date:
    year = today.year - 1
    day = min(today.day, calendar.monthrange(year, today.month)[1])
    return date(year, today.month, day)


def _window_start(
    read_from: date,
    complete_at: datetime | None,
    complete_mailbox: str,
    *,
    mailbox: str,
    now: datetime,
) -> date:
    since = read_from
    if complete_at is not None and complete_at <= now and complete_mailbox == mailbox:
        week_before = timezone.localdate(complete_at) - timedelta(days=7)
        if week_before > since:
            since = week_before
    return since


@sensitive_variables()
def start_sign_in(
    *,
    session_key: str,
    redirect: str,
    client: OAuthClient | None = None,
    now: datetime | None = None,
) -> str:
    """Start one in-memory PKCE S256 sign-in attempt and return Google's authorization URL."""
    global _attempt
    if not session_key:
        raise SignInRefused
    checked_redirect = _checked_redirect(redirect)
    if client is not None:
        chosen_client = _checked_client(client)
    else:
        existing = adapters.gmail_keys().get()
        if existing is None or not existing.client_id or not existing.client_secret:
            raise NotConnected
        chosen_client = existing.client

    started_at = vault.clock.now() if now is None else now
    state = secrets.token_urlsafe(32)
    verifier = secrets.token_urlsafe(64)
    challenge = _pkce_challenge(verifier)
    url = adapters.google_sign_in().address_for(
        chosen_client, state=state, challenge=challenge, redirect=checked_redirect
    )
    attempt = _SignInAttempt(
        session_key=session_key,
        state=state,
        verifier=verifier,
        redirect=checked_redirect,
        client=chosen_client,
        started_at=started_at,
    )
    with _attempt_lock:
        _attempt = attempt
    return url


@sensitive_variables()
def finish_sign_in(
    *,
    session_key: str,
    query: Mapping[str, str],
    now: datetime,
) -> SignInResult:
    """Verify the in-memory attempt, exchange the code, check scope and mailbox, then store."""
    global _attempt
    with _key_lock:
        generation = _disconnect_generation

    returned_state = query.get("state", "")
    with _attempt_lock:
        attempt = _attempt
        if attempt is None:
            raise SignInRefused
        if now < attempt.started_at or now - attempt.started_at >= SIGN_IN_LIFETIME:
            _attempt = None
            raise SignInRefused
        if not (
            _same_secret(session_key, attempt.session_key)
            and _same_secret(returned_state, attempt.state)
        ):
            raise SignInRefused
        _attempt = None

    if query.get("error"):
        raise SignInRefused
    code = query.get("code", "")
    if not code:
        raise SignInRefused

    try:
        tokens = adapters.google_sign_in().exchange(
            attempt.client,
            code=code,
            verifier=attempt.verifier,
            redirect=attempt.redirect,
        )
    except KeyRefused:
        raise SignInRefused from None
    except NoAnswer:
        raise SignInNoAnswer from None
    except ClientGone:
        with _key_lock:
            try:
                current = adapters.gmail_keys().get()
            except GmailKeyError:
                current = None
            if (
                current is not None
                and current.is_connected
                and _same_secret(current.client_id, attempt.client.client_id)
                and _same_secret(current.client_secret, attempt.client.client_secret)
            ):
                _record_failure(MailReadingProblem.CLIENT_GONE, now=now)
        raise

    if not tokens.refresh_token or GMAIL_READONLY_SCOPE not in tokens.scopes:
        raise SignInRefused

    box = adapters.mail_box(
        attempt.client,
        tokens.refresh_token,
        access_token=tokens.access_token,
    )
    address = ""
    problem = MailReadingProblem.NONE
    try:
        address = box.address().strip().lower()
    except ApiOff:
        problem = MailReadingProblem.API_OFF
    except NoAnswer:
        problem = MailReadingProblem.NO_ANSWER
    else:
        if not is_right_mailbox(address):
            raise WrongMailbox

    with _key_lock:
        if _disconnect_generation != generation:
            raise SignInRefused
        adapters.gmail_keys().set(
            StoredGmailKey(
                client_id=attempt.client.client_id,
                client_secret=attempt.client.client_secret,
                refresh_token=tokens.refresh_token,
                address=address,
            )
        )
        with transaction.atomic():
            row = _get_or_create_reading()
            row.connected_at = now
            row.problem = problem
            row.failing_since = None
            row.save(update_fields=["connected_at", "problem", "failing_since"])
    return SignInResult(address=address, problem=problem)


@sensitive_variables()
def _read_unlocked(*, key: StoredGmailKey, now: datetime) -> ReadResult:
    reading = selectors.mail_reading_row(mode=PrivacyMode.PUBLIC)
    today = timezone.localdate(now)
    if reading is None or reading.read_from is None or reading.read_from > today:
        raise NoReadFromDate

    if reading.complete_at is not None and reading.complete_at > now:
        with transaction.atomic():
            MailReading.objects.filter(pk=reading.pk).update(complete_at=None, complete_mailbox="")
        reading.complete_at = None
        reading.complete_mailbox = ""

    box = adapters.mail_box(key.client, key.refresh_token)
    if key.address:
        address = key.address
        if not is_right_mailbox(address):
            _record_failure(MailReadingProblem.WRONG_MAILBOX, now=now)
            raise WrongMailbox
    else:
        try:
            address = box.address().strip().lower()
        except GmailError as error:
            try:
                still_connected = _still_holds_token(key.refresh_token)
            except GmailKeyError:
                _record_key_store_failure(now=now)
                raise
            if not still_connected:
                return ReadResult(entered=0, waiting=0, has_more=False, stopped=True)
            _record_failure(_problem_for(error), now=now)
            raise
        with _key_lock:
            try:
                if not _still_holds_token(key.refresh_token):
                    return ReadResult(entered=0, waiting=0, has_more=False, stopped=True)
                if not is_right_mailbox(address):
                    _record_failure(MailReadingProblem.WRONG_MAILBOX, now=now)
                    raise WrongMailbox
                adapters.gmail_keys().set(
                    StoredGmailKey(
                        client_id=key.client_id,
                        client_secret=key.client_secret,
                        refresh_token=key.refresh_token,
                        address=address,
                    )
                )
            except GmailKeyError:
                _record_key_store_failure(now=now)
                raise

    fingerprint = mailbox_of(address)
    since = _window_start(
        reading.read_from,
        reading.complete_at,
        reading.complete_mailbox,
        mailbox=fingerprint,
        now=now,
    )

    try:
        all_ids = box.ids_since(since)
    except GmailError as error:
        try:
            still_connected = _still_holds_token(key.refresh_token)
        except GmailKeyError:
            _record_key_store_failure(now=now)
            raise
        if not still_connected:
            return ReadResult(entered=0, waiting=0, has_more=False, stopped=True)
        _record_failure(_problem_for(error), now=now)
        raise

    known_ids = selectors.existing_mail_message_ids(all_ids, mode=PrivacyMode.PUBLIC)
    unread_ids = [mid for mid in all_ids if mid not in known_ids]
    has_more = len(unread_ids) > MAX_MAILS_PER_RUN
    to_fetch = unread_ids[:MAX_MAILS_PER_RUN]

    entered = 0
    waiting = 0
    had_skipped_error = False
    last_skipped_error: NoAnswer | None = None
    consecutive_errors = 0
    aborted_error: GmailError | None = None

    for batch_ids in batched(to_fetch, MAIL_BATCH_SIZE, strict=False):
        try:
            still_connected = _still_holds_token(key.refresh_token)
        except GmailKeyError:
            _record_key_store_failure(now=now)
            raise
        if not still_connected:
            return ReadResult(entered=entered, waiting=waiting, has_more=False, stopped=True)

        batch_raws: list[RawMail] = []
        for mid in batch_ids:
            try:
                raw = box.raw(mid)
            except NotFound:
                consecutive_errors = 0
                continue
            except (KeyRefused, ClientGone, ApiOff) as error:
                aborted_error = error
                break
            except NoAnswer as error:
                if error.network:
                    aborted_error = error
                    break
                had_skipped_error = True
                last_skipped_error = error
                consecutive_errors += 1
                if consecutive_errors >= 2:
                    aborted_error = error
                    break
                continue
            else:
                consecutive_errors = 0
                batch_raws.append(raw)

        if batch_raws:
            taken = take_mails(batch_raws, mailbox=fingerprint, now=now)
            entered += taken.entered
            waiting += taken.waiting

        if aborted_error is not None:
            break

    with _key_lock:
        try:
            still_connected = _still_holds_token(key.refresh_token)
        except GmailKeyError:
            _record_key_store_failure(now=now)
            raise
        if not still_connected:
            return ReadResult(entered=entered, waiting=waiting, has_more=False, stopped=True)

        if aborted_error is not None:
            _record_failure(_problem_for(aborted_error), now=now)
            raise aborted_error
        if had_skipped_error:
            _record_failure(MailReadingProblem.NO_ANSWER, now=now)
            raise (last_skipped_error or NoAnswer())

        _record_success(now=now, complete=not has_more, mailbox=fingerprint)
    return ReadResult(entered=entered, waiting=waiting, has_more=has_more)


def start_reading(day: date, *, now: datetime) -> ReadResult:
    """Save the chosen start day, empty `complete_at`, and read from `day`."""
    today = timezone.localdate(now)
    if not (twelve_months_before(today) <= day <= today):
        raise InvalidReadFromDate
    if not _read_lock.acquire(blocking=False):
        raise MailReadBusy
    try:
        try:
            key = adapters.gmail_keys().get()
        except GmailKeyError:
            _record_key_store_failure(now=now)
            raise
        if key is None or not key.is_connected:
            raise NotConnected
        try:
            with transaction.atomic():
                row = _get_or_create_reading()
                row.read_from = day
                row.complete_at = None
                row.complete_mailbox = ""
                fields = ["read_from", "complete_at", "complete_mailbox"]
                if row.connected_at is None:
                    row.connected_at = now
                    fields.append("connected_at")
                row.save(update_fields=fields)
            return _read_unlocked(key=key, now=now)
        except GmailError:
            raise
        except Exception:
            _record_unexpected_failure(now=now)
            raise
    finally:
        _read_lock.release()


def read_new_mails(*, now: datetime) -> ReadResult:
    """Read new bank mails within the window, holding a non-blocking lock."""
    if not _read_lock.acquire(blocking=False):
        raise MailReadBusy
    try:
        try:
            key = adapters.gmail_keys().get()
        except GmailKeyError:
            _record_key_store_failure(now=now)
            raise
        if key is None or not key.is_connected:
            raise NotConnected
        try:
            return _read_unlocked(key=key, now=now)
        except GmailError:
            raise
        except Exception:
            _record_unexpected_failure(now=now)
            raise
    finally:
        _read_lock.release()


def read_after_sync() -> None:
    """Hook called after every automatic sync; does nothing without a connection."""
    with suppress(GmailError):
        read_new_mails(now=vault.clock.now())


@sensitive_variables()
def _record_preview_problem(
    refresh_token: str, problem: MailReadingProblem, *, now: datetime
) -> None:
    if problem not in _PREVIEW_PROBLEMS:
        return
    with _key_lock:
        try:
            if not _still_holds_token(refresh_token):
                return
        except GmailKeyError:
            return
        _record_failure(problem, now=now)


@sensitive_variables()
def _clear_preview_problem(refresh_token: str) -> None:
    with _key_lock:
        try:
            if not _still_holds_token(refresh_token):
                return
        except GmailKeyError:
            return
        with transaction.atomic():
            row = MailReading.objects.first()
            if row is None or row.problem == MailReadingProblem.UNEXPECTED:
                return
            if row.problem != MailReadingProblem.NONE or row.failing_since is not None:
                row.problem = MailReadingProblem.NONE
                row.failing_since = None
                row.save(update_fields=["problem", "failing_since"])


@sensitive_variables()
def preview(*, now: datetime) -> MailPreview:
    """Preview the newest 20 bank mails without saving any mail, updating connection problems."""
    key = adapters.gmail_keys().get()
    if key is None or not key.is_connected:
        raise NotConnected
    box = adapters.mail_box(key.client, key.refresh_token)
    try:
        address = key.address or box.address().strip().lower()
        if not is_right_mailbox(address):
            raise WrongMailbox
        minor_units = {
            c.code: c.minor_units for c in selectors.currency_options(mode=PrivacyMode.PUBLIC)
        }
        ids = box.newest(PREVIEW_LIMIT)
        items: list[PreviewMail] = []
        for mid in ids:
            try:
                raw = box.raw(mid)
            except NotFound:
                continue
            parsed = bank_mails.read_mail(raw.data, minor_units=minor_units)
            moment = parsed.occurred_at if parsed.occurred_at is not None else raw.sent_at
            items.append(
                PreviewMail(
                    message_id=raw.message_id,
                    sent_at=raw.sent_at,
                    day=timezone.localdate(moment),
                    read=parsed,
                )
            )
    except (KeyRefused, ClientGone, ApiOff, WrongMailbox) as error:
        _record_preview_problem(key.refresh_token, _problem_for(error), now=now)
        raise
    _clear_preview_problem(key.refresh_token)
    return MailPreview(address=address, mails=tuple(items))


def disconnect() -> None:
    """Remove token and address on this machine, end any attempt, keep client and reading window."""
    global _disconnect_generation
    _clear_sign_in_attempt()
    with _key_lock:
        _disconnect_generation += 1
        existing = adapters.gmail_keys().get()
        if existing is not None:
            adapters.gmail_keys().set(
                StoredGmailKey(
                    client_id=existing.client_id,
                    client_secret=existing.client_secret,
                    refresh_token="",
                    address="",
                )
            )
        with transaction.atomic():
            row = MailReading.objects.first()
            if row is not None:
                row.problem = MailReadingProblem.NONE
                row.failing_since = None
                row.connected_at = None
                row.save(update_fields=["problem", "failing_since", "connected_at"])


def _long_failure_prefix(reading: MailReading, *, now: datetime) -> str:
    if reading.failing_since is None or now - reading.failing_since < FAILING_ALERT_AFTER:
        return ""
    since_at = next(
        (
            moment
            for moment in (reading.last_ok_at, reading.connected_at)
            if moment is not None and moment <= now
        ),
        reading.failing_since,
    )
    return f"App chưa đọc được thư từ {timezone.localdate(since_at):%d/%m/%Y}."


def connection_state(*, now: datetime) -> ConnectionState:
    """Current Gmail connection state and owner-facing texts for page, home box and API."""
    reading = selectors.mail_reading_row(mode=PrivacyMode.PUBLIC)
    today = timezone.localdate(now)
    raw_read_from = reading.read_from if reading is not None else None
    effective_read_from = (
        None if (raw_read_from is None or raw_read_from > today) else raw_read_from
    )
    try:
        key = adapters.gmail_keys().get()
    except GmailKeyError:
        reason = str(MailReadingProblem.KEY_STORE.label)
        prefix = (
            _long_failure_prefix(reading, now=now)
            if reading is not None and reading.connected_at is not None
            else ""
        )
        page_message = f"{prefix} {reason}" if prefix else reason
        return ConnectionState(
            connected=False,
            has_client=False,
            needs_day=False,
            address="",
            read_from=effective_read_from,
            last_ok_at=reading.last_ok_at if reading is not None else None,
            problem=MailReadingProblem.KEY_STORE,
            page_message=page_message,
            home_message=prefix,
        )

    if key is None or not key.is_connected:
        has_client = bool(key is not None and key.client_id and key.client_secret)
        return ConnectionState(
            connected=False,
            has_client=has_client,
            needs_day=False,
            address="",
            read_from=effective_read_from,
            last_ok_at=reading.last_ok_at if reading is not None else None,
            problem=MailReadingProblem.NONE,
            page_message="",
            home_message="",
        )

    last_ok_at = reading.last_ok_at if reading is not None else None
    needs_day = effective_read_from is None
    raw_problem = (
        MailReadingProblem(reading.problem)
        if reading is not None and reading.problem
        else MailReadingProblem.NONE
    )
    if raw_problem == MailReadingProblem.KEY_STORE:
        raw_problem = MailReadingProblem.NONE

    if raw_problem in (MailReadingProblem.KEY_REFUSED, MailReadingProblem.CLIENT_GONE):
        message = str(raw_problem.label)
        return ConnectionState(
            connected=True,
            has_client=True,
            needs_day=needs_day,
            address=key.address,
            read_from=effective_read_from,
            last_ok_at=last_ok_at,
            problem=raw_problem,
            page_message=message,
            home_message=message,
        )

    if needs_day:
        no_day = NoReadFromDate.public_message
        if raw_problem == MailReadingProblem.NO_ANSWER:
            page_message = SignInNoAnswer.public_message
        elif raw_problem:
            page_message = str(raw_problem.label)
        else:
            page_message = no_day
        return ConnectionState(
            connected=True,
            has_client=True,
            needs_day=True,
            address=key.address,
            read_from=None,
            last_ok_at=last_ok_at,
            problem=raw_problem,
            page_message=page_message,
            home_message=no_day,
        )

    reason = str(raw_problem.label) if raw_problem else ""
    prefix = _long_failure_prefix(reading, now=now) if reading is not None else ""
    if prefix:
        page_message = f"{prefix} {reason}" if reason else prefix
        home_message = prefix
    else:
        page_message = reason
        home_message = ""

    return ConnectionState(
        connected=True,
        has_client=True,
        needs_day=False,
        address=key.address,
        read_from=effective_read_from,
        last_ok_at=last_ok_at,
        problem=raw_problem,
        page_message=page_message,
        home_message=home_message,
    )
