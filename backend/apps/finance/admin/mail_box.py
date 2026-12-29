"""Thin admin views and OAuth callback for connecting Gmail on 'Thư ngân hàng'."""

from __future__ import annotations

import json
import logging
from collections.abc import Mapping
from contextlib import suppress
from dataclasses import dataclass, field
from datetime import date, datetime
from typing import TYPE_CHECKING, Literal

from django.contrib import admin, messages
from django.core.exceptions import PermissionDenied
from django.core.files.uploadedfile import UploadedFile
from django.http import (
    HttpRequest,
    HttpResponse,
    HttpResponseNotAllowed,
    HttpResponseRedirect,
)
from django.http.request import split_domain_port
from django.template.response import TemplateResponse
from django.urls import path, reverse
from django.utils import timezone
from django.utils.cache import patch_cache_control
from django.views.decorators.debug import sensitive_variables

from apps.finance import bank_mails, displays, services
from apps.finance.admin.helpers import single_value
from apps.finance.models import LedgerEntry, MailProblem, MailReadingProblem
from apps.users import selectors as user_reads
from apps.vault import services as vault

logger = logging.getLogger(__name__)

MAX_CLIENT_FILE_BYTES = 64 * 1024
GOOGLE_SETUP_URL = "https://console.cloud.google.com/auth/overview/personal"
GMAIL_API_URL = "https://console.cloud.google.com/apis/library/gmail.googleapis.com"
GOOGLE_CONNECTIONS_URL = "https://myaccount.google.com/connections"

CONNECTED_FIRST_MESSAGE = "Đã kết nối. Bấm “Xem thử” để kiểm tra, rồi chọn ngày bắt đầu đọc."
CONNECTED_SHORT_MESSAGE = "Đã kết nối."
RECONNECTED_MESSAGE = "Đã kết nối lại. App đọc tiếp thư mới."
DISCONNECTED_MESSAGE = "Đã ngắt kết nối. Các giao dịch đã ghi vẫn còn."
DISCONNECT_FAILED_MESSAGE = "Chưa ngắt được kết nối. Thử lại sau vài phút."
PREVIEW_UNEXPECTED_MESSAGE = "App gặp lỗi khi đọc thư. Thử lại sau vài phút."
ALREADY_CONNECTED_MESSAGE = "Gmail vẫn đang kết nối, không cần làm lại."
SIGN_IN_REFUSED_RECONNECT_MESSAGE = (
    "Chưa kết nối: bạn chưa cho phép hoặc trang đã hết hạn. Bấm “Kết nối lại” lần nữa."
)

_RECONNECT_PROBLEMS = frozenset({MailReadingProblem.KEY_REFUSED, MailReadingProblem.WRONG_MAILBOX})
_STILL_CONNECTED_PROBLEMS = frozenset(
    {
        MailReadingProblem.NONE,
        MailReadingProblem.API_OFF,
        MailReadingProblem.NO_ANSWER,
        MailReadingProblem.UNEXPECTED,
    }
)

PanelKind = Literal["key_store", "setup", "disconnected", "connected_no_day", "connected"]

if TYPE_CHECKING:
    from django.urls.resolvers import URLPattern

    class _MailBoxAdminBase(admin.ModelAdmin[LedgerEntry]):
        def _render_mail_page(
            self,
            request: HttpRequest,
            *,
            preview: services.MailPreview | None = None,
        ) -> TemplateResponse: ...
else:
    _MailBoxAdminBase = object


@dataclass(frozen=True, slots=True)
class PreviewRowView:
    day_text: str
    kind_text: str
    payee_text: str = field(repr=False)
    amount_text: str = field(repr=False)
    tail_text: str
    status_text: str


@dataclass(frozen=True, slots=True)
class PreviewView:
    rows: tuple[PreviewRowView, ...]


@dataclass(frozen=True, slots=True)
class MailBoxView:
    panel: PanelKind
    page_message: str
    note_message: str
    connected_line: str = field(repr=False)
    reading_line: str
    show_reconnect: bool
    show_gmail_api_link: bool
    show_disconnect: bool
    read_from_input: str
    min_read_from: str
    max_read_from: str
    preview: PreviewView | None
    connect_url: str
    reconnect_url: str
    preview_url: str
    start_url: str
    read_url: str
    disconnect_url: str
    google_setup_url: str
    gmail_api_url: str
    google_connections_url: str


def _preview_status(read: bank_mails.ReadMail) -> str:
    if read.problem == MailProblem.CHECK_FAILED:
        return "Không chắc do ngân hàng gửi"
    if read.problem == MailProblem.NOT_READ:
        return "Không đọc được"
    if read.is_other:
        return "Thư khác"
    return "Đọc được"


def mail_box_context(
    state: services.ConnectionState,
    *,
    now: datetime,
    preview: services.MailPreview | None,
    minor_units: Mapping[str, int],
) -> MailBoxView:
    """Build display-only context for the Gmail section of 'Thư ngân hàng'."""
    if state.problem == MailReadingProblem.KEY_STORE:
        panel: PanelKind = "key_store"
    elif state.problem == MailReadingProblem.CLIENT_GONE or (
        not state.connected and not state.has_client
    ):
        panel = "setup"
    elif not state.connected:
        panel = "disconnected"
    elif state.needs_day:
        panel = "connected_no_day"
    else:
        panel = "connected"

    shown_address = state.address or (preview.address if preview is not None else "")
    connected_line = (
        f"Đã kết nối với {shown_address}." if shown_address else "Đã kết nối với Gmail."
    )

    reading_line = ""
    if panel == "connected" and state.read_from is not None:
        if state.last_ok_at is not None:
            local_ok = timezone.localtime(state.last_ok_at)
            reading_line = (
                f"Đọc thư từ {state.read_from:%d/%m/%Y}. "
                f"Lần đọc gần nhất: {local_ok:%d/%m/%Y %H:%M}."
            )
        else:
            reading_line = f"Đọc thư từ {state.read_from:%d/%m/%Y}. Chưa đọc lần nào."

    today = timezone.localdate(now)
    min_day = services.twelve_months_before(today)
    read_from_input = (
        state.read_from.isoformat() if state.read_from is not None else today.isoformat()
    )

    preview_view: PreviewView | None = None
    if preview is not None:
        rows = tuple(
            PreviewRowView(
                day_text=f"{item.day:%d/%m/%Y}",
                kind_text=str(item.read.kind.label),
                payee_text=(
                    (item.read.subject or "—")
                    if item.read.is_other
                    else (item.read.payee_name or item.read.payee or "—")
                ),
                amount_text=displays.mail_amount_display(
                    item.read.amount_text, item.read.currency_code, minor_units=minor_units
                )
                or "—",
                tail_text=item.read.tail or "—",
                status_text=_preview_status(item.read),
            )
            for item in preview.mails
        )
        preview_view = PreviewView(rows=rows)

    is_plain_no_day = panel == "connected_no_day" and state.problem == MailReadingProblem.NONE
    return MailBoxView(
        panel=panel,
        page_message="" if is_plain_no_day else state.page_message,
        note_message=state.page_message if is_plain_no_day else "",
        connected_line=connected_line,
        reading_line=reading_line,
        show_reconnect=state.problem in _RECONNECT_PROBLEMS,
        show_gmail_api_link=(
            panel in ("connected_no_day", "connected")
            and state.problem == MailReadingProblem.API_OFF
        ),
        show_disconnect=panel in ("connected_no_day", "connected"),
        read_from_input=read_from_input,
        min_read_from=min_day.isoformat(),
        max_read_from=today.isoformat(),
        preview=preview_view,
        connect_url=reverse("admin:finance_ledger_mail_connect"),
        reconnect_url=reverse("admin:finance_ledger_mail_reconnect"),
        preview_url=reverse("admin:finance_ledger_mail_preview"),
        start_url=reverse("admin:finance_ledger_mail_start"),
        read_url=reverse("admin:finance_ledger_mail_read"),
        disconnect_url=reverse("admin:finance_ledger_mail_disconnect"),
        google_setup_url=GOOGLE_SETUP_URL,
        gmail_api_url=GMAIL_API_URL,
        google_connections_url=GOOGLE_CONNECTIONS_URL,
    )


def localhost_redirect_url(request: HttpRequest, *, path: str | None = None) -> str | None:
    """When `request` came on `localhost`, return `path` (or the full path) on `127.0.0.1`."""
    domain, port = split_domain_port(request.get_host())
    if domain != "localhost":
        return None
    host = f"127.0.0.1:{port}" if port else "127.0.0.1"
    target = request.get_full_path() if path is None else path
    return f"http://{host}{target}"


def _callback_redirect(request: HttpRequest) -> str:
    _, port = split_domain_port(request.get_host())
    if not port:
        port = request.get_port()
    if not (port.isascii() and port.isdigit() and 1 <= int(port) <= 65535):
        raise services.SignInRefused
    return f"http://127.0.0.1:{port}/"


def _is_printable_ascii(text: str) -> bool:
    return bool(text) and all(0x21 <= ord(ch) <= 0x7E for ch in text)


@sensitive_variables()
def _parse_client_file(uploaded: UploadedFile[bytes] | None) -> services.OAuthClient:
    """Read a Desktop app OAuth JSON file in memory (at most 64 KB) and extract its client."""
    if uploaded is None:
        raise services.InvalidClientValue
    if uploaded.size is not None and uploaded.size > MAX_CLIENT_FILE_BYTES:
        raise services.InvalidClientValue
    raw = uploaded.read(MAX_CLIENT_FILE_BYTES + 1)
    if not raw or len(raw) > MAX_CLIENT_FILE_BYTES:
        raise services.InvalidClientValue
    try:
        data = json.loads(raw)
    except ValueError, RecursionError:
        raise services.InvalidClientValue from None
    if not isinstance(data, dict):
        raise services.InvalidClientValue
    installed = data.get("installed")
    if not isinstance(installed, dict):
        raise services.InvalidClientValue
    client_id = installed.get("client_id")
    client_secret = installed.get("client_secret")
    if not (isinstance(client_id, str) and isinstance(client_secret, str)):
        raise services.InvalidClientValue
    client_id = client_id.strip()
    client_secret = client_secret.strip()
    if not (_is_printable_ascii(client_id) and _is_printable_ascii(client_secret)):
        raise services.InvalidClientValue
    return services.OAuthClient(client_id=client_id, client_secret=client_secret)


def _page_already_shows(state: services.ConnectionState, message: str) -> bool:
    if not message:
        return False
    if message in state.page_message:
        return True
    return (
        not state.connected and state.has_client and message == services.NotConnected.public_message
    )


def _flash_unless_shown(request: HttpRequest, message: str, *, now: datetime, level: int) -> None:
    """Flash a message unless the page's own state text will already show it."""
    try:
        state: services.ConnectionState | None = services.connection_state(now=now)
    except Exception:
        state = None
    if state is not None and _page_already_shows(state, message):
        return
    messages.add_message(request, level, message)


def _error_unless_shown(request: HttpRequest, message: str, *, now: datetime) -> None:
    _flash_unless_shown(request, message, now=now, level=messages.ERROR)


def _callback_response(response: HttpResponse) -> HttpResponse:
    response["Referrer-Policy"] = "no-referrer"
    patch_cache_control(response, no_store=True)
    return response


@sensitive_variables()
def gmail_callback_view(request: HttpRequest) -> HttpResponse:
    """Root `/` handler: drops query to admin home without `state`, else finishes OAuth.

    Runs outside `admin_view` so a logged-out callback never redirects to `/admin/login/?next=…`
    carrying `code` and `state`; every path ends on a clean URL with no-referrer and no-store.
    """
    if request.method != "GET":
        return _callback_response(HttpResponseNotAllowed(["GET"]))
    if "state" not in request.GET:
        return _callback_response(HttpResponseRedirect(reverse("admin:index")))

    mail_url = reverse("admin:finance_ledger_mail")
    user = request.user
    if not (
        user.is_authenticated
        and user.is_active
        and user.is_staff
        and user.has_perm("finance.change_ledgerentry")
    ):
        return _callback_response(HttpResponseRedirect(mail_url))

    now = vault.clock.now()
    try:
        if (
            len(request.GET.getlist("state")) != 1
            or len(request.GET.getlist("code")) > 1
            or len(request.GET.getlist("error")) > 1
        ):
            raise services.SignInRefused
        query: dict[str, str] = {}
        for key in ("state", "code", "error"):
            value = single_value(request.GET, key)
            if value is not None:
                query[key] = value

        result = services.finish_sign_in(
            session_key=user_reads.session_key(request),
            query=query,
            now=now,
        )
        if result.problem != MailReadingProblem.NONE:
            messages.success(request, CONNECTED_SHORT_MESSAGE)
        else:
            state = services.connection_state(now=now)
            if state.read_from is None:
                messages.success(request, CONNECTED_FIRST_MESSAGE)
            else:
                messages.success(request, RECONNECTED_MESSAGE)
    except services.SignInRefused:
        with suppress(Exception):
            state = services.connection_state(now=now)
            if state.connected and state.problem in _STILL_CONNECTED_PROBLEMS:
                messages.info(request, ALREADY_CONNECTED_MESSAGE)
            elif (state.connected and state.problem in _RECONNECT_PROBLEMS) or (
                not state.connected and state.has_client
            ):
                messages.error(request, SIGN_IN_REFUSED_RECONNECT_MESSAGE)
            else:
                messages.error(request, services.SignInRefused.public_message)
    except services.GmailError as error:
        with suppress(Exception):
            _error_unless_shown(request, error.public_message, now=now)
    except Exception as error:
        # Log only the type: the exception message could quote a code, token or client value.
        logger.warning("gmail callback failed (%s)", type(error).__name__)
        with suppress(Exception):
            messages.error(request, services.SignInNoAnswer.public_message)
    return _callback_response(HttpResponseRedirect(mail_url))


def _parse_day(raw: str | None) -> date | None:
    if raw is None:
        return None
    text = raw.strip()
    if len(text) != 10:
        return None
    try:
        return date.fromisoformat(text)
    except ValueError:
        return None


def _notify_read_result(
    request: HttpRequest, result: services.ReadResult, *, now: datetime
) -> None:
    if result.stopped:
        _flash_unless_shown(request, result.message(), now=now, level=messages.WARNING)
    else:
        messages.success(request, result.message())


class LedgerMailBoxAdminMixin(_MailBoxAdminBase):
    """POST-only actions for connecting, previewing, starting, reading and disconnecting Gmail."""

    def get_urls(self) -> list[URLPattern]:
        custom = [
            path(
                "mail/connect/",
                self.admin_site.admin_view(self.mail_connect_view),
                name="finance_ledger_mail_connect",
            ),
            path(
                "mail/reconnect/",
                self.admin_site.admin_view(self.mail_reconnect_view),
                name="finance_ledger_mail_reconnect",
            ),
            path(
                "mail/preview/",
                self.admin_site.admin_view(self.mail_preview_view),
                name="finance_ledger_mail_preview",
            ),
            path(
                "mail/start/",
                self.admin_site.admin_view(self.mail_start_view),
                name="finance_ledger_mail_start",
            ),
            path(
                "mail/read/",
                self.admin_site.admin_view(self.mail_read_view),
                name="finance_ledger_mail_read",
            ),
            path(
                "mail/disconnect/",
                self.admin_site.admin_view(self.mail_disconnect_view),
                name="finance_ledger_mail_disconnect",
            ),
        ]
        return [*custom, *super().get_urls()]

    def _check_post_action(self, request: HttpRequest) -> HttpResponse | None:
        if request.method == "GET":
            if not self.has_view_or_change_permission(request):
                raise PermissionDenied
            return HttpResponseRedirect(reverse("admin:finance_ledger_mail"))
        if request.method != "POST":
            return HttpResponseNotAllowed(["GET", "POST"])
        if not self.has_change_permission(request):
            raise PermissionDenied
        return None

    @sensitive_variables()
    def mail_connect_view(self, request: HttpRequest) -> HttpResponse:
        early = self._check_post_action(request)
        if early is not None:
            return early
        mail_url = reverse("admin:finance_ledger_mail")
        on_127 = localhost_redirect_url(request, path=mail_url)
        if on_127 is not None:
            return HttpResponseRedirect(on_127)
        try:
            client = _parse_client_file(request.FILES.get("client_file"))
            auth_url = services.start_sign_in(
                session_key=user_reads.session_key(request),
                redirect=_callback_redirect(request),
                client=client,
                now=vault.clock.now(),
            )
        except services.GmailError as error:
            messages.error(request, error.public_message)
            return HttpResponseRedirect(mail_url)
        except Exception as error:
            logger.warning("gmail connect failed (%s)", type(error).__name__)
            messages.error(request, services.SignInNoAnswer.public_message)
            return HttpResponseRedirect(mail_url)
        response = HttpResponseRedirect(auth_url)
        response["Referrer-Policy"] = "no-referrer"
        return response

    @sensitive_variables()
    def mail_reconnect_view(self, request: HttpRequest) -> HttpResponse:
        early = self._check_post_action(request)
        if early is not None:
            return early
        mail_url = reverse("admin:finance_ledger_mail")
        on_127 = localhost_redirect_url(request, path=mail_url)
        if on_127 is not None:
            return HttpResponseRedirect(on_127)
        now = vault.clock.now()
        try:
            auth_url = services.start_sign_in(
                session_key=user_reads.session_key(request),
                redirect=_callback_redirect(request),
                client=None,
                now=now,
            )
        except services.GmailError as error:
            _error_unless_shown(request, error.public_message, now=now)
            return HttpResponseRedirect(mail_url)
        except Exception as error:
            logger.warning("gmail reconnect failed (%s)", type(error).__name__)
            messages.error(request, services.SignInNoAnswer.public_message)
            return HttpResponseRedirect(mail_url)
        response = HttpResponseRedirect(auth_url)
        response["Referrer-Policy"] = "no-referrer"
        return response

    def mail_preview_view(self, request: HttpRequest) -> HttpResponse:
        early = self._check_post_action(request)
        if early is not None:
            return early
        mail_url = reverse("admin:finance_ledger_mail")
        now = vault.clock.now()
        try:
            result = services.preview(now=now)
        except services.NoAnswer:
            _error_unless_shown(request, services.SignInNoAnswer.public_message, now=now)
            return HttpResponseRedirect(mail_url)
        except services.GmailError as error:
            _error_unless_shown(request, error.public_message, now=now)
            return HttpResponseRedirect(mail_url)
        except Exception as error:
            logger.warning("gmail preview failed (%s)", type(error).__name__)
            _error_unless_shown(request, PREVIEW_UNEXPECTED_MESSAGE, now=now)
            return HttpResponseRedirect(mail_url)
        return self._render_mail_page(request, preview=result)

    def mail_start_view(self, request: HttpRequest) -> HttpResponse:
        early = self._check_post_action(request)
        if early is not None:
            return early
        mail_url = reverse("admin:finance_ledger_mail")
        chosen_day = _parse_day(single_value(request.POST, "read_from"))
        if chosen_day is None:
            messages.error(request, services.InvalidReadFromDate.public_message)
            return HttpResponseRedirect(mail_url)
        now = vault.clock.now()
        try:
            result = services.start_reading(chosen_day, now=now)
        except services.GmailError as error:
            _error_unless_shown(request, error.public_message, now=now)
        except Exception as error:
            logger.warning("gmail start reading failed (%s)", type(error).__name__)
            _error_unless_shown(request, str(MailReadingProblem.UNEXPECTED.label), now=now)
        else:
            _notify_read_result(request, result, now=now)
        return HttpResponseRedirect(mail_url)

    def mail_read_view(self, request: HttpRequest) -> HttpResponse:
        early = self._check_post_action(request)
        if early is not None:
            return early
        mail_url = reverse("admin:finance_ledger_mail")
        now = vault.clock.now()
        try:
            result = services.read_new_mails(now=now)
        except services.GmailError as error:
            _error_unless_shown(request, error.public_message, now=now)
        except Exception as error:
            logger.warning("gmail read failed (%s)", type(error).__name__)
            _error_unless_shown(request, str(MailReadingProblem.UNEXPECTED.label), now=now)
        else:
            _notify_read_result(request, result, now=now)
        return HttpResponseRedirect(mail_url)

    def mail_disconnect_view(self, request: HttpRequest) -> HttpResponse:
        early = self._check_post_action(request)
        if early is not None:
            return early
        mail_url = reverse("admin:finance_ledger_mail")
        now = vault.clock.now()
        try:
            services.disconnect()
        except services.GmailError as error:
            _error_unless_shown(request, error.public_message, now=now)
        except Exception as error:
            logger.warning("gmail disconnect failed (%s)", type(error).__name__)
            messages.error(request, DISCONNECT_FAILED_MESSAGE)
        else:
            messages.success(request, DISCONNECTED_MESSAGE)
        return HttpResponseRedirect(mail_url)
