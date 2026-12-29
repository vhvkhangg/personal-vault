"""HTTP, admin page, callback, home box, logging filter and API tests for Gmail setup."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.contrib.auth import get_user_model
from django.contrib.auth.models import Permission
from django.core.files.uploadedfile import SimpleUploadedFile
from django.test import Client

from apps.finance import adapters, services
from apps.finance.adapters import (
    GMAIL_READONLY_SCOPE,
    ApiOff,
    ClientGone,
    GmailKeyError,
    KeyRefused,
    NoAnswer,
    OAuthClient,
    RawMail,
    StoredGmailKey,
    TokenAnswer,
)
from apps.finance.models import (
    MAIL_READING_ID,
    BankMail,
    CategoryFlow,
    LedgerEntry,
    MailReading,
    MailReadingProblem,
)
from apps.finance.tests.factories import make_category, make_wallet
from apps.finance.tests.gmail_fakes import FakeGmailKeys, FakeGoogleSignIn, FakeMailBox
from apps.finance.tests.mail_samples import (
    advertising_mail,
    mb_card_mail,
    mb_transfer_mail,
    momo_mail,
)
from apps.vault import services as vault_services
from shared.privacy import PrivacyMode
from tests.helpers import OWNER_PASSWORD, make_owner_client, unlock

pytestmark = pytest.mark.django_db

VN = ZoneInfo("Asia/Ho_Chi_Minh")
T0 = datetime(2026, 12, 29, 7, 5, tzinfo=UTC)  # 2026-12-29 14:05 Vietnam time
START = date(2026, 10, 1)

ADMIN_HOME = "/admin/"
ADMIN_MAIL = "/admin/finance/ledgerentry/mail/"
ADMIN_MAIL_CONNECT = "/admin/finance/ledgerentry/mail/connect/"
ADMIN_MAIL_RECONNECT = "/admin/finance/ledgerentry/mail/reconnect/"
ADMIN_MAIL_PREVIEW = "/admin/finance/ledgerentry/mail/preview/"
ADMIN_MAIL_START = "/admin/finance/ledgerentry/mail/start/"
ADMIN_MAIL_READ = "/admin/finance/ledgerentry/mail/read/"
ADMIN_MAIL_DISCONNECT = "/admin/finance/ledgerentry/mail/disconnect/"
ADMIN_LEDGER = "/admin/finance/ledgerentry/"
ADMIN_REVIEW = "/admin/finance/ledgerentry/review/"
CALLBACK_PATH = "/"
API_BANK_MAIL = "/api/bank-mail"
API_BANK_MAIL_READ = "/api/bank-mail/read"

CLIENT_A = OAuthClient("cid-synthetic-a", "csec-synthetic-a")
CLIENT_B = OAuthClient("cid-synthetic-b", "csec-synthetic-b")
ADDR_A = "bank-page-test@gmail.example"


class _FakeClock:
    def __init__(self, current: datetime) -> None:
        self.current = current

    def now(self) -> datetime:
        return self.current


@dataclass
class _GmailEnv:
    keys: FakeGmailKeys
    sign_in: FakeGoogleSignIn
    box: FakeMailBox
    clock: _FakeClock


@pytest.fixture
def env(monkeypatch: pytest.MonkeyPatch) -> _GmailEnv:
    clock = _FakeClock(T0)
    monkeypatch.setattr(vault_services, "clock", clock)
    keys = FakeGmailKeys()
    sign_in = FakeGoogleSignIn()
    box = FakeMailBox(email_address=ADDR_A)
    monkeypatch.setattr(adapters, "gmail_keys", lambda: keys)
    monkeypatch.setattr(adapters, "google_sign_in", lambda: sign_in)
    monkeypatch.setattr(
        adapters,
        "mail_box",
        lambda client, refresh_token, *, access_token="", sign_in=None: box,
    )
    return _GmailEnv(keys=keys, sign_in=sign_in, box=box, clock=clock)


@pytest.fixture
def owner() -> Client:
    return make_owner_client()


def _client_file(
    client_id: str = CLIENT_A.client_id,
    client_secret: str = CLIENT_A.client_secret,
    *,
    wrapper: str = "installed",
    name: str = "client_secret.json",
) -> SimpleUploadedFile:
    payload = json.dumps({wrapper: {"client_id": client_id, "client_secret": client_secret}})
    return SimpleUploadedFile(name, payload.encode("utf-8"), content_type="application/json")


def _connect(env: _GmailEnv, *, address: str = ADDR_A, read_from: date | None = None) -> None:
    env.box.email_address = address
    env.keys.set(
        StoredGmailKey(
            client_id=CLIENT_A.client_id,
            client_secret=CLIENT_A.client_secret,
            refresh_token="rt-page-test",
            address=address,
        )
    )
    MailReading.objects.update_or_create(
        pk=MAIL_READING_ID,
        defaults={
            "read_from": read_from,
            "connected_at": env.clock.current,
            "problem": MailReadingProblem.NONE,
            "failing_since": None,
            "last_ok_at": None,
        },
    )


def _card_raw(mid: str, *, when: datetime = T0, payee: str = "SHOP PREVIEW") -> RawMail:
    local = when.astimezone(VN)
    return RawMail(
        message_id=mid,
        sent_at=when,
        data=mb_card_mail(occurred=local.strftime("%Y-%m-%d %H:%M:%S"), payee=payee),
    )


# --- Every state of "Thư ngân hàng" with its texts and buttons ------------------------


def test_mail_page_states_texts_and_buttons(owner: Client, env: _GmailEnv) -> None:
    # 1. No client file yet: steps 1 to 4, notice above step 4, Google links, "Kết nối với Gmail".
    r1 = owner.get(ADMIN_MAIL)
    assert r1.status_code == 200
    h1 = r1.content.decode()
    assert "Bấm “Mở trang Google” và đăng nhập đúng Gmail nhận thư ngân hàng." in h1
    assert "https://console.cloud.google.com/auth/overview/personal" in h1
    assert "Bấm “Download JSON” để tải file chìa khóa. Google chỉ cho tải một lần." in h1
    assert "Bấm “Mở trang Gmail API” rồi bấm Enable." in h1
    assert "https://console.cloud.google.com/apis/library/gmail.googleapis.com" in h1
    scope_notice = (
        "Quyền Google cấp là đọc cả hộp thư, vì Google không có quyền hẹp hơn. "
        "App chỉ hỏi thư của ba địa chỉ: mbebanking@mbbank.com.vn, "
        "mbcard@mbbank.com.vn, no-reply@momo.vn."
    )
    step4_text = (
        "Chọn file vừa tải ở đây, bấm “Kết nối với Gmail” và cho phép đọc thư. "
        "Google sẽ đưa bạn về lại trang này."
    )
    assert scope_notice in h1
    assert step4_text in h1
    assert h1.index(scope_notice) < h1.index(step4_text)
    assert (
        "Kết nối xong trên các máy muốn dùng thì xóa file đó trong thư mục Tải xuống được rồi."
        in h1
    )
    assert "Kết nối với Gmail" in h1
    assert "Kết nối lại" not in h1
    assert "Ngắt kết nối" not in h1
    assert "Đọc thư ngay" not in h1
    assert "Xem thử" not in h1

    # 2. Client file no longer counts (CLIENT_GONE): problem first, then steps 1 to 4 + connect.
    _connect(env, read_from=START)
    MailReading.objects.update(problem=MailReadingProblem.CLIENT_GONE)
    r_gone = owner.get(ADMIN_MAIL)
    h_gone = r_gone.content.decode()
    gone_text = "File chìa khóa này không còn dùng được: làm lại từ bước 1."
    assert gone_text in h_gone
    assert h_gone.index(gone_text) < h_gone.index("Bấm “Mở trang Google”")
    assert "Kết nối với Gmail" in h_gone
    assert "Đọc thư ngay" not in h_gone
    assert "Kết nối lại" not in h_gone

    # 3. Not connected, client kept: status text, "Kết nối lại", closed "Chọn file khác" with steps.
    services.disconnect()
    r2 = owner.get(ADMIN_MAIL)
    h2 = r2.content.decode()
    assert "Chưa kết nối với Gmail." in h2
    assert "Kết nối lại" in h2
    assert "<details>" in h2 or "<details " in h2
    assert "Chọn file khác" in h2
    assert "Bấm “Mở trang Google”" in h2
    assert "Kết nối với Gmail" in h2
    assert "Ngắt kết nối" not in h2
    assert "Đọc thư ngay" not in h2

    # 4a. Connected, no day, with address: plain paragraph after connected line, NO errornote.
    _connect(env, address=ADDR_A, read_from=None)
    r3 = owner.get(ADMIN_MAIL)
    h3 = r3.content.decode()
    no_day_text = "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."
    assert no_day_text in h3
    assert f"Đã kết nối với {ADDR_A}." in h3
    assert h3.index(f"Đã kết nối với {ADDR_A}.") < h3.index(no_day_text)
    assert 'class="errornote"' not in h3
    assert 'role="alert"' not in h3
    assert "Xem thử" in h3
    assert "Đọc thư từ ngày" in h3
    assert 'value="2026-12-29"' in h3
    assert "Bắt đầu đọc" in h3
    assert "Ngắt kết nối" in h3
    assert "https://myaccount.google.com/connections" in h3
    assert "Máy kia vẫn đọc thư. Muốn thôi hẳn trên cả hai máy: gỡ quyền của app ở" in h3
    assert "Đọc thư ngay" not in h3
    assert "Kết nối lại" not in h3

    # 4b. Connected, no day, address not known yet -> "Đã kết nối với Gmail."
    _connect(env, address="", read_from=None)
    r3b = owner.get(ADMIN_MAIL)
    h3b = r3b.content.decode()
    assert "Đã kết nối với Gmail." in h3b
    assert "Đã kết nối với ." not in h3b

    # 5a. Connected, day chosen, never read yet -> "Chưa đọc lần nào."
    _connect(env, address=ADDR_A, read_from=START)
    r4a = owner.get(ADMIN_MAIL)
    h4a = r4a.content.decode()
    assert f"Đã kết nối với {ADDR_A}." in h4a
    assert "Đọc thư từ 01/10/2026. Chưa đọc lần nào." in h4a
    assert "Đọc thư ngay" in h4a
    assert "Xem thử" in h4a
    assert "Đổi ngày bắt đầu đọc" in h4a
    assert "Ngắt kết nối" in h4a
    assert "Kết nối lại" not in h4a

    # 5b. Connected, day chosen, with last_ok_at (Vietnam local time 14:05).
    MailReading.objects.update(last_ok_at=T0)
    r4b = owner.get(ADMIN_MAIL)
    h4b = r4b.content.decode()
    assert "Đọc thư từ 01/10/2026. Lần đọc gần nhất: 29/12/2026 14:05." in h4b

    # 6. Key is refused: problem first, connected view AND "Kết nối lại".
    MailReading.objects.update(problem=MailReadingProblem.KEY_REFUSED)
    r5 = owner.get(ADMIN_MAIL)
    h5 = r5.content.decode()
    refused_text = "Gmail cần kết nối lại nên chưa đọc được thư mới."
    assert refused_text in h5
    assert h5.index(refused_text) < h5.index(f"Đã kết nối với {ADDR_A}.")
    assert "Kết nối lại" in h5
    assert "Đọc thư ngay" in h5
    assert "Ngắt kết nối" in h5

    # 6b. Stored NO_ANSWER, API_OFF (with Gmail API link in both connected panels),
    #     WRONG_MAILBOX (with "Kết nối lại"), UNEXPECTED, and 3-day text.
    MailReading.objects.update(
        read_from=START,
        last_ok_at=datetime(2026, 12, 22, 3, 0, tzinfo=UTC),
        failing_since=T0 - timedelta(days=1),
        problem=MailReadingProblem.NO_ANSWER,
    )
    h_na = owner.get(ADMIN_MAIL).content.decode()
    assert "Không kết nối được với Gmail. App tự thử lại sau 15 phút." in h_na

    MailReading.objects.update(failing_since=T0 - timedelta(days=3))
    h_3d = owner.get(ADMIN_MAIL).content.decode()
    assert (
        "App chưa đọc được thư từ 22/12/2026. "
        "Không kết nối được với Gmail. App tự thử lại sau 15 phút." in h_3d
    )

    MailReading.objects.update(failing_since=T0, problem=MailReadingProblem.API_OFF)
    h_api_conn = owner.get(ADMIN_MAIL).content.decode()
    api_off_text = (
        "Chưa bật Gmail API: bấm “Mở trang Gmail API”, bấm Enable, đợi vài phút rồi bấm “Xem thử”."
    )
    assert api_off_text in h_api_conn
    assert "https://console.cloud.google.com/apis/library/gmail.googleapis.com" in h_api_conn
    assert "Mở trang Gmail API" in h_api_conn

    MailReading.objects.update(read_from=None, problem=MailReadingProblem.API_OFF)
    h_api_noday = owner.get(ADMIN_MAIL).content.decode()
    assert api_off_text in h_api_noday
    assert 'class="errornote" role="alert"' in h_api_noday
    assert h_api_noday.index(api_off_text) < h_api_noday.index(f"Đã kết nối với {ADDR_A}.")
    assert no_day_text not in h_api_noday
    assert "Mở trang Gmail API" in h_api_noday

    MailReading.objects.update(read_from=START, problem=MailReadingProblem.WRONG_MAILBOX)
    h_wm = owner.get(ADMIN_MAIL).content.decode()
    assert (
        "Đây là hộp thư khác với hộp thư đang dùng: đăng nhập đúng Gmail nhận thư ngân hàng."
        in h_wm
    )
    assert "Kết nối lại" in h_wm

    MailReading.objects.update(problem=MailReadingProblem.UNEXPECTED)
    h_unexp = owner.get(ADMIN_MAIL).content.decode()
    assert "App gặp lỗi khi đọc thư. App tự thử lại sau 15 phút." in h_unexp

    # 6c. Stored KEY_STORE while key IS readable -> normal buttons show (with and without day).
    MailReading.objects.update(read_from=None, problem=MailReadingProblem.KEY_STORE)
    h_ks_noday = owner.get(ADMIN_MAIL).content.decode()
    assert "Bắt đầu đọc" in h_ks_noday
    assert "Xem thử" in h_ks_noday
    MailReading.objects.update(read_from=START, problem=MailReadingProblem.KEY_STORE)
    h_ks_day = owner.get(ADMIN_MAIL).content.decode()
    assert "Đọc thư ngay" in h_ks_day
    assert "Xem thử" in h_ks_day

    # 7. Windows does not give the key: ONLY that text, no steps and no buttons.
    env.keys.error = GmailKeyError()
    r6 = owner.get(ADMIN_MAIL)
    h6 = r6.content.decode()
    assert "Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại." in h6
    assert "Kết nối với Gmail" not in h6
    assert "Kết nối lại" not in h6
    assert "Đọc thư ngay" not in h6
    assert "Xem thử" not in h6
    assert "Ngắt kết nối" not in h6
    assert "Bắt đầu đọc" not in h6


# --- File validation, localhost redirect, connect/callback/preview/start/read/disconnect


@pytest.mark.parametrize(
    "upload",
    [
        None,
        SimpleUploadedFile("bad.json", b"not json", content_type="application/json"),
        SimpleUploadedFile("list.json", b"[1, 2]", content_type="application/json"),
        _client_file(wrapper="web"),
        _client_file(client_id=""),
        _client_file(client_id="   "),
        _client_file(client_secret=""),
        _client_file(client_secret="   "),
        _client_file(client_id="", client_secret=""),
        _client_file(client_id="   ", client_secret="   "),
        _client_file(client_id="bad id with space"),
        _client_file(client_secret="bí-mật-tiếng-việt"),
        _client_file(client_id="bad\x00id"),
        SimpleUploadedFile(
            "deep.json",
            (b"[" * 2000) + (b"]" * 2000),
            content_type="application/json",
        ),
        SimpleUploadedFile(
            "too_big.json",
            json.dumps(
                {
                    "installed": {
                        "client_id": "cid",
                        "client_secret": "sec",
                        "pad": "x" * (65 * 1024),
                    }
                }
            ).encode("utf-8"),
            content_type="application/json",
        ),
        SimpleUploadedFile(
            "just_over.json",
            (
                '{"installed":{"client_id":"cid","client_secret":"sec","pad":"'
                + "a" * (64 * 1024)
                + '"}}'
            ).encode("utf-8"),
            content_type="application/json",
        ),
    ],
)
def test_connect_rejects_wrong_web_and_oversized_files(
    owner: Client, env: _GmailEnv, upload: SimpleUploadedFile | None
) -> None:
    data = {"client_file": upload} if upload is not None else {}
    resp = owner.post(ADMIN_MAIL_CONNECT, data, follow=True)
    assert resp.status_code == 200
    assert resp.redirect_chain == [(ADMIN_MAIL, 302)]
    assert (
        "File này không phải file chìa khóa “Desktop app” tải từ Google." in resp.content.decode()
    )
    assert env.keys.get() is None


def test_localhost_redirects_to_127_before_file_and_port_goes_to_google(
    owner: Client, env: _GmailEnv
) -> None:
    r_port = owner.get(f"{ADMIN_MAIL}?p=2", HTTP_HOST="localhost:8765")
    assert r_port.status_code == 302
    assert r_port["Location"] == f"http://127.0.0.1:8765{ADMIN_MAIL}?p=2"

    r_bare = owner.get(ADMIN_MAIL, HTTP_HOST="localhost")
    assert r_bare.status_code == 302
    assert r_bare["Location"] == f"http://127.0.0.1{ADMIN_MAIL}"

    # Connect builds redirect_uri from the request port, always http://127.0.0.1:<port>/.
    r_go = owner.post(
        ADMIN_MAIL_CONNECT,
        {"client_file": _client_file()},
        HTTP_HOST="127.0.0.1:9123",
    )
    assert r_go.status_code == 302
    assert r_go["Referrer-Policy"] == "no-referrer"
    parsed = urlsplit(r_go["Location"])
    assert parsed.scheme == "https"
    assert parsed.netloc == "accounts.google.com"
    params = parse_qs(parsed.query)
    assert params["redirect_uri"] == ["http://127.0.0.1:9123/"]
    assert params["prompt"] == ["consent select_account"]


def test_full_connect_preview_start_read_more_disconnect_reconnect_flow(
    owner: Client, env: _GmailEnv
) -> None:
    make_wallet("MB", opened_on=date(2026, 1, 1), mail_tails="4321")
    make_category("Ăn uống", flow=CategoryFlow.EXPENSE)

    # 1. Connect with valid Desktop app JSON -> Google -> callback -> first-time message.
    go = owner.post(ADMIN_MAIL_CONNECT, {"client_file": _client_file()}, HTTP_HOST="127.0.0.1:8765")
    assert go.status_code == 302
    state = parse_qs(urlsplit(go["Location"]).query)["state"][0]

    cb = owner.get(
        f"{CALLBACK_PATH}?state={state}&code=auth-code-1",
        HTTP_HOST="127.0.0.1:8765",
    )
    assert cb.status_code == 302
    assert cb["Location"] == ADMIN_MAIL
    assert cb["Referrer-Policy"] == "no-referrer"
    assert "no-store" in cb["Cache-Control"]
    after_cb = owner.get(ADMIN_MAIL)
    assert (
        "Đã kết nối. Bấm “Xem thử” để kiểm tra, rồi chọn ngày bắt đầu đọc."
        in after_cb.content.decode()
    )

    # 2. Preview with 0 mails -> empty message, nothing saved.
    p_empty = owner.post(ADMIN_MAIL_PREVIEW)
    assert p_empty.status_code == 200
    h_empty = p_empty.content.decode()
    assert "Đây chỉ là xem thử, app chưa lưu gì." in h_empty
    assert "Không thấy thư nào của ba địa chỉ này trong Gmail." in h_empty
    assert BankMail.objects.count() == 0

    # 3. Preview with all 4 statuses: readable, not read, check failed, other -> 200, nothing saved.
    env.box.mails = {
        "p_ok": _card_raw("p_ok", when=T0, payee="CAFE XEM THU"),
        "p_bad": RawMail("p_bad", T0, mb_transfer_mail(amount="GARBAGE")),
        "p_forged": RawMail("p_forged", T0, momo_mail(auth_results="mx.google.com; dmarc=fail")),
        "p_other": RawMail("p_other", T0, advertising_mail(subject="Thư quảng cáo")),
    }
    p_full = owner.post(ADMIN_MAIL_PREVIEW)
    assert p_full.status_code == 200
    h_full = p_full.content.decode()
    assert "Đây chỉ là xem thử, app chưa lưu gì." in h_full
    assert "CAFE XEM THU" in h_full
    assert "Đọc được" in h_full
    assert "Không đọc được" in h_full
    assert "Không chắc do ngân hàng gửi" in h_full
    assert "Thư khác" in h_full
    assert BankMail.objects.count() == 0
    assert LedgerEntry.objects.count() == 0

    # 4. Invalid start days: future, 13 months back, empty/garbage.
    for bad_day in ("2026-12-30", "2025-11-28", "", "not-a-date"):
        r_bad = owner.post(ADMIN_MAIL_START, {"read_from": bad_day}, follow=True)
        assert "Chọn một ngày trong 12 tháng gần đây, không sau hôm nay." in r_bad.content.decode()
    assert MailReading.objects.get().read_from is None

    # 5. Valid start day with 201 mails -> reads 200, reports mails left for next run.
    env.box.mails = {
        f"m{i:03d}": _card_raw(f"m{i:03d}", when=T0 - timedelta(minutes=210 - i))
        for i in range(201)
    }
    r_start = owner.post(ADMIN_MAIL_START, {"read_from": "2026-12-01"}, follow=True)
    h_start = r_start.content.decode()
    assert "Đã đọc thư: tự ghi 0 khoản, 200 khoản chờ xem lại." in h_start
    assert "Còn thư chưa đọc, app đọc tiếp sau 15 phút." in h_start
    assert BankMail.objects.count() == 200

    # 6. "Đọc thư ngay" reads the remaining 1 mail, then a second read says "Không có thư mới."
    r_more = owner.post(ADMIN_MAIL_READ, follow=True)
    assert "Đã đọc thư: tự ghi 0 khoản, 1 khoản chờ xem lại." in r_more.content.decode()
    assert "Còn thư chưa đọc" not in r_more.content.decode()
    r_none = owner.post(ADMIN_MAIL_READ, follow=True)
    assert "Không có thư mới." in r_none.content.decode()

    # 7. Disconnect -> message, client kept, day kept.
    r_disc = owner.post(ADMIN_MAIL_DISCONNECT, follow=True)
    h_disc = r_disc.content.decode()
    assert "Đã ngắt kết nối. Các giao dịch đã ghi vẫn còn." in h_disc
    assert "Chưa kết nối với Gmail." in h_disc
    assert "Kết nối lại" in h_disc

    # 8. Reconnect without file -> callback says "Đã kết nối lại. App đọc tiếp thư mới."
    r_re = owner.post(ADMIN_MAIL_RECONNECT, HTTP_HOST="127.0.0.1:8765")
    assert r_re.status_code == 302
    re_state = parse_qs(urlsplit(r_re["Location"]).query)["state"][0]
    r_re_cb = owner.get(
        f"{CALLBACK_PATH}?state={re_state}&code=auth-code-2",
        HTTP_HOST="127.0.0.1:8765",
        follow=True,
    )
    assert "Đã kết nối lại. App đọc tiếp thư mới." in r_re_cb.content.decode()

    # 9. Disconnect then "Chọn file khác" uploads a second valid client JSON (CLIENT_B).
    owner.post(ADMIN_MAIL_DISCONNECT)
    r_other = owner.post(
        ADMIN_MAIL_CONNECT,
        {"client_file": _client_file(CLIENT_B.client_id, CLIENT_B.client_secret)},
        HTTP_HOST="127.0.0.1:8765",
    )
    assert r_other.status_code == 302
    assert parse_qs(urlsplit(r_other["Location"]).query)["client_id"] == [CLIENT_B.client_id]


# --- Callback edge cases: without state, HEAD, logged out, no perm, denied, exception -


def test_callback_without_state_head_logged_out_no_perm_denied_and_exception(
    owner: Client, env: _GmailEnv, caplog: pytest.LogCaptureFixture
) -> None:
    # 1. Without state -> redirect to /admin/, query dropped, no-referrer, no-store.
    anon = Client()
    r_bare = anon.get(f"{CALLBACK_PATH}?foo=1&code=dropped-code")
    assert r_bare.status_code == 302
    assert r_bare["Location"] == ADMIN_HOME
    assert r_bare["Referrer-Policy"] == "no-referrer"
    assert "no-store" in r_bare["Cache-Control"]

    # Start a real sign-in attempt for owner.
    go = owner.post(ADMIN_MAIL_CONNECT, {"client_file": _client_file()}, HTTP_HOST="127.0.0.1:8765")
    state = parse_qs(urlsplit(go["Location"]).query)["state"][0]

    # 2. HEAD exchanges nothing and leaves the attempt intact; POST is 405.
    r_head = owner.head(f"{CALLBACK_PATH}?state={state}&code=head-code")
    assert r_head.status_code == 405
    assert env.sign_in.exchange_calls == []
    assert owner.post(CALLBACK_PATH, {"state": state}).status_code == 405

    # 3. Logged out with state -> redirects directly to clean mail page (NOT login?next=/?code=...),
    #    exchanges nothing.
    r_out = anon.get(f"{CALLBACK_PATH}?state={state}&code=logged-out-code")
    assert r_out.status_code == 302
    assert r_out["Location"] == ADMIN_MAIL
    assert "code" not in r_out["Location"]
    assert "state" not in r_out["Location"]
    assert r_out["Referrer-Policy"] == "no-referrer"
    assert "no-store" in r_out["Cache-Control"]
    assert env.sign_in.exchange_calls == []

    # 4. Staff without change_ledgerentry -> redirects to clean mail page, exchanges nothing.
    owner_user = get_user_model().objects.get()
    owner_user.is_superuser = False
    owner_user.save(update_fields=["is_superuser"])
    view_perm = Permission.objects.get(
        content_type__app_label="finance", codename="view_ledgerentry"
    )
    owner_user.user_permissions.add(view_perm)
    r_ro = owner.get(f"{CALLBACK_PATH}?state={state}&code=ro-code")
    assert r_ro.status_code == 302
    assert r_ro["Location"] == ADMIN_MAIL
    assert env.sign_in.exchange_calls == []
    owner_user.is_superuser = True
    owner_user.save(update_fields=["is_superuser"])

    # 4b. After HEAD / logged-out / read-only probes, the SAME attempt still finishes cleanly!
    r_finish = owner.get(
        f"{CALLBACK_PATH}?state={state}&code=good-code-after-head",
        HTTP_HOST="127.0.0.1:8765",
    )
    assert r_finish.status_code == 302
    assert r_finish["Location"] == ADMIN_MAIL
    assert len(env.sign_in.exchange_calls) == 1
    stored_key = env.keys.get()
    assert stored_key is not None
    assert stored_key.is_connected
    # Clear message and reset for the refused cases below.
    owner.get(ADMIN_MAIL)
    env.keys.stored = None
    MailReading.objects.all().delete()
    env.sign_in.exchange_calls.clear()

    # 5. error=access_denied (no client kept) -> refused message naming "Kết nối với Gmail".
    go_deny = owner.post(
        ADMIN_MAIL_CONNECT, {"client_file": _client_file()}, HTTP_HOST="127.0.0.1:8765"
    )
    state_deny = parse_qs(urlsplit(go_deny["Location"]).query)["state"][0]
    r_denied = owner.get(f"{CALLBACK_PATH}?state={state_deny}&error=access_denied")
    assert r_denied.status_code == 302
    assert r_denied["Location"] == ADMIN_MAIL
    assert r_denied["Referrer-Policy"] == "no-referrer"
    assert "no-store" in r_denied["Cache-Control"]
    assert (
        "Chưa kết nối: bạn chưa cho phép hoặc trang đã hết hạn. Bấm “Kết nối với Gmail” lần nữa."
        in owner.get(ADMIN_MAIL).content.decode()
    )
    assert env.sign_in.exchange_calls == []

    # 6. Unexpected exception during callback -> clean redirect, logs ONLY type, try-again text.
    go2 = owner.post(
        ADMIN_MAIL_CONNECT, {"client_file": _client_file()}, HTTP_HOST="127.0.0.1:8765"
    )
    state2 = parse_qs(urlsplit(go2["Location"]).query)["state"][0]
    env.sign_in.exchange_result = RuntimeError("SECRET-BOOM-CODE-999")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        r_boom = owner.get(f"{CALLBACK_PATH}?state={state2}&code=CANARY-CB-CODE")
    assert r_boom.status_code == 302
    assert r_boom["Location"] == ADMIN_MAIL
    assert r_boom["Referrer-Policy"] == "no-referrer"
    assert "no-store" in r_boom["Cache-Control"]
    assert "RuntimeError" in caplog.text
    assert "SECRET-BOOM-CODE-999" not in caplog.text
    assert "CANARY-CB-CODE" not in caplog.text
    assert (
        "Không kết nối được với Gmail. Thử lại sau vài phút."
        in owner.get(ADMIN_MAIL).content.decode()
    )


# --- Read-only staff & method restrictions --------------------------------------------


def test_readonly_staff_sees_state_and_no_buttons_and_gets_403_on_actions(
    owner: Client, env: _GmailEnv
) -> None:
    user = get_user_model().objects.get()
    user.is_superuser = False
    user.save(update_fields=["is_superuser"])
    view_perm = Permission.objects.get(
        content_type__app_label="finance", codename="view_ledgerentry"
    )
    user.user_permissions.add(view_perm)

    def _main_content(html: str) -> str:
        start = html.index('<div id="content"')
        end = html.index('<footer id="footer"')
        return html[start:end]

    # Check every state shows its text and NO buttons/forms inside page content.
    _connect(env, address=ADDR_A, read_from=START)
    MailReading.objects.update(last_ok_at=T0, problem=MailReadingProblem.KEY_REFUSED)
    html_connected = _main_content(owner.get(ADMIN_MAIL).content.decode())
    assert f"Đã kết nối với {ADDR_A}." in html_connected
    assert "Đọc thư từ 01/10/2026. Lần đọc gần nhất: 29/12/2026 14:05." in html_connected
    assert "Gmail cần kết nối lại nên chưa đọc được thư mới." in html_connected
    assert "<form" not in html_connected
    assert "<button" not in html_connected
    assert "Đọc thư ngay" not in html_connected
    assert "Kết nối lại" not in html_connected
    assert "Xem thử" not in html_connected
    assert "Ngắt kết nối" not in html_connected

    services.disconnect()
    html_disc = _main_content(owner.get(ADMIN_MAIL).content.decode())
    assert "Chưa kết nối với Gmail." in html_disc
    assert "<form" not in html_disc
    assert "<button" not in html_disc

    env.keys.stored = None
    html_setup = _main_content(owner.get(ADMIN_MAIL).content.decode())
    assert "Bấm “Mở trang Google”" in html_setup
    assert "<form" not in html_setup
    assert "<button" not in html_setup

    _connect(env, address=ADDR_A, read_from=None)
    html_no_day = _main_content(owner.get(ADMIN_MAIL).content.decode())
    assert f"Đã kết nối với {ADDR_A}." in html_no_day
    assert "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư." in html_no_day
    assert "<form" not in html_no_day
    assert "<button" not in html_no_day

    MailReading.objects.update(problem=MailReadingProblem.API_OFF)
    html_api = _main_content(owner.get(ADMIN_MAIL).content.decode())
    assert "console.cloud.google.com/apis/library/gmail.googleapis.com" not in html_api
    assert "<form" not in html_api
    assert "<button" not in html_api

    MailReading.objects.update(problem=MailReadingProblem.CLIENT_GONE)
    html_gone = _main_content(owner.get(ADMIN_MAIL).content.decode())
    assert "File chìa khóa này không còn dùng được: làm lại từ bước 1." in html_gone
    assert "<form" not in html_gone
    assert "<button" not in html_gone

    env.keys.error = GmailKeyError()
    html_ks = _main_content(owner.get(ADMIN_MAIL).content.decode())
    assert (
        "Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại."
        in html_ks
    )
    assert "<form" not in html_ks
    assert "<button" not in html_ks
    env.keys.error = None

    # Every acting POST endpoint returns 403 for read-only staff, while GET redirects to mail page.
    action_urls = (
        ADMIN_MAIL_CONNECT,
        ADMIN_MAIL_RECONNECT,
        ADMIN_MAIL_PREVIEW,
        ADMIN_MAIL_START,
        ADMIN_MAIL_READ,
        ADMIN_MAIL_DISCONNECT,
    )
    for url in action_urls:
        assert owner.post(url, {}).status_code == 403, url
        r_get = owner.get(url)
        assert r_get.status_code == 302, url
        assert r_get["Location"] == ADMIN_MAIL, url
        assert owner.put(url).status_code == 405, url

    # Without view_ledgerentry either, GET on action endpoints returns 403.
    user.user_permissions.clear()
    for url in action_urls:
        assert owner.get(url).status_code == 403, url

    # Grant change_ledgerentry -> GET still redirects to mail page, PUT/DELETE are 405.
    change_perm = Permission.objects.get(
        content_type__app_label="finance", codename="change_ledgerentry"
    )
    user.user_permissions.add(change_perm)
    for url in action_urls:
        r_get = owner.get(url)
        assert r_get.status_code == 302, url
        assert r_get["Location"] == ADMIN_MAIL, url
        assert owner.delete(url).status_code == 405, url

    # Logged out POST -> login -> lands cleanly on ADMIN_MAIL (200), never a blank 405.
    anon = Client()
    r_post_out = anon.post(ADMIN_MAIL_READ)
    assert r_post_out.status_code == 302
    assert r_post_out["Location"].startswith("/admin/login/?next=")
    next_url = parse_qs(urlsplit(r_post_out["Location"]).query)["next"][0]
    login_resp = anon.post(
        "/admin/login/",
        {"username": user.username, "password": OWNER_PASSWORD, "next": next_url},
        follow=True,
    )
    assert login_resp.status_code == 200
    assert login_resp.redirect_chain[-1] == (ADMIN_MAIL, 302)


# --- Home box in every case -----------------------------------------------------------


def test_home_box_shows_first_four_mail_problems_only(owner: Client, env: _GmailEnv) -> None:
    # Default (not connected): no Gmail line.
    h0 = owner.get(ADMIN_HOME).content.decode()
    assert ADMIN_MAIL not in h0
    assert "Gmail" not in h0

    # 1. KEY_REFUSED.
    _connect(env, address=ADDR_A, read_from=START)
    MailReading.objects.update(problem=MailReadingProblem.KEY_REFUSED)
    h1 = owner.get(ADMIN_HOME).content.decode()
    assert "Gmail cần kết nối lại nên chưa đọc được thư mới." in h1
    assert ADMIN_MAIL in h1
    assert ADDR_A not in h1

    # 2. CLIENT_GONE.
    MailReading.objects.update(problem=MailReadingProblem.CLIENT_GONE)
    h2 = owner.get(ADMIN_HOME).content.decode()
    assert "File chìa khóa này không còn dùng được: làm lại từ bước 1." in h2

    # 3. Connected, no day chosen.
    MailReading.objects.update(read_from=None, problem=MailReadingProblem.NONE)
    h3 = owner.get(ADMIN_HOME).content.decode()
    assert "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư." in h3

    # 4. Failing for 3 days (and NOT at 2 days).
    dec22 = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    MailReading.objects.update(
        read_from=START,
        last_ok_at=dec22,
        failing_since=T0 - timedelta(days=2),
        problem=MailReadingProblem.NO_ANSWER,
    )
    h_2d = owner.get(ADMIN_HOME).content.decode()
    assert "App chưa đọc được thư từ" not in h_2d

    MailReading.objects.update(failing_since=T0 - timedelta(days=3))
    h_3d = owner.get(ADMIN_HOME).content.decode()
    assert "App chưa đọc được thư từ 22/12/2026." in h_3d
    assert ADMIN_MAIL in h_3d
    assert ADDR_A not in h_3d


# --- API: GET /api/bank-mail connection & POST /api/bank-mail/read --------------------


def test_api_bank_mail_connection_and_read_endpoint(owner: Client, env: _GmailEnv) -> None:
    # 1. Not connected: connection state + POST /api/bank-mail/read -> 400.
    r0 = owner.get(API_BANK_MAIL)
    assert r0.status_code == 200
    assert r0.json()["connection"] == {
        "connected": False,
        "reading_from": None,
        "last_ok_at": None,
        "problem": "",
    }
    r_read_nc = owner.post(API_BANK_MAIL_READ)
    assert r_read_nc.status_code == 400
    assert r_read_nc.json() == {"detail": "Chưa kết nối với Gmail."}

    # 2. Connected, no day: connection has problem text, address absent; read -> 400.
    _connect(env, address=ADDR_A, read_from=None)
    r1 = owner.get(API_BANK_MAIL)
    assert r1.json()["connection"] == {
        "connected": True,
        "reading_from": None,
        "last_ok_at": None,
        "problem": "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư.",
    }
    assert ADDR_A not in r1.content.decode()
    r_read_nd = owner.post(API_BANK_MAIL_READ)
    assert r_read_nd.status_code == 400
    assert r_read_nd.json() == {"detail": "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."}

    # 3. Connected with day: read returns 200 {entered, waiting, more}; same in PRIVATE mode.
    assert Client().post(API_BANK_MAIL_READ).status_code == 401
    MailReading.objects.update(read_from=START)
    env.box.mails = {"apim1": _card_raw("apim1", when=T0)}
    r_ok = owner.post(API_BANK_MAIL_READ)
    assert (r_ok.status_code, r_ok.json()) == (200, {"entered": 0, "waiting": 1, "more": False})

    r2 = owner.get(API_BANK_MAIL)
    conn2 = r2.json()["connection"]
    assert conn2["connected"] is True
    assert conn2["reading_from"] == "2026-10-01"
    assert conn2["last_ok_at"] is not None
    assert conn2["problem"] == ""
    assert ADDR_A not in r2.content.decode()

    unlock(owner)
    assert owner.get(API_BANK_MAIL).json() == r2.json()
    assert owner.post("/api/nsfw/bank-mail/read").json() == {
        "entered": 0,
        "waiting": 0,
        "more": False,
    }

    # 3b. > 200 mails -> more=True.
    env.box.mails = {
        f"b{i:03d}": _card_raw(f"b{i:03d}", when=T0 - timedelta(minutes=210 - i))
        for i in range(201)
    }
    r_more = owner.post(API_BANK_MAIL_READ)
    assert (r_more.status_code, r_more.json()) == (
        200,
        {"entered": 0, "waiting": 200, "more": True},
    )

    # 4. 409 while another run is going.
    busy_answer: list[tuple[int, dict[str, object]]] = []

    def call_api_while_running(mid: str) -> RawMail | None:
        if mid == "apim2" and not busy_answer:
            resp = owner.post(API_BANK_MAIL_READ)
            busy_answer.append((resp.status_code, resp.json()))
        return None

    env.box.mails = {"apim2": _card_raw("apim2", when=T0)}
    env.box.on_raw = call_api_while_running
    r_first = owner.post(API_BANK_MAIL_READ)
    assert r_first.status_code == 200
    assert busy_answer == [(409, {"detail": "Đang đọc thư, đợi một chút."})]
    env.box.on_raw = None

    # 5. Other GmailError subclasses -> 400 with exact spec texts.
    for error, expected_detail in (
        (KeyRefused(), "Gmail cần kết nối lại nên chưa đọc được thư mới."),
        (ClientGone(), "File chìa khóa này không còn dùng được: làm lại từ bước 1."),
        (
            ApiOff(),
            "Chưa bật Gmail API: bấm “Mở trang Gmail API”, bấm Enable, "
            "đợi vài phút rồi bấm “Xem thử”.",
        ),
        (NoAnswer(), "Không kết nối được với Gmail. App tự thử lại sau 15 phút."),
    ):
        env.box.ids_since_error = error
        err_resp = owner.post(API_BANK_MAIL_READ)
        assert err_resp.status_code == 400
        assert err_resp.json() == {"detail": expected_detail}
    env.box.ids_since_error = None

    env.keys.error = GmailKeyError()
    ks_resp = owner.post(API_BANK_MAIL_READ)
    assert ks_resp.status_code == 400
    expected_ks = (
        "Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại."
    )
    assert ks_resp.json() == {"detail": expected_ks}
    ks_get = owner.get(API_BANK_MAIL)
    assert ks_get.json()["connection"]["problem"] == expected_ks


def test_api_read_unforeseen_error_answers_400_and_hides_canary(
    owner: Client, env: _GmailEnv, caplog: pytest.LogCaptureFixture
) -> None:
    _connect(env, address=ADDR_A, read_from=START)
    env.box.ids_since_error = RuntimeError("CANARY-API-PAYEE-5555")
    with caplog.at_level(logging.DEBUG):
        resp = owner.post(API_BANK_MAIL_READ)
    assert resp.status_code == 400
    assert resp.json() == {"detail": "App gặp lỗi khi đọc thư. App tự thử lại sau 15 phút."}
    assert "CANARY-API-PAYEE-5555" not in resp.content.decode()
    assert "CANARY-API-PAYEE-5555" not in caplog.text
    assert "RuntimeError" in caplog.text


def test_preview_state_updates_pagination_and_action_fallback_messages(
    owner: Client, env: _GmailEnv, caplog: pytest.LogCaptureFixture
) -> None:
    # 1. Preview discovers KeyRefused -> page shows "Kết nối lại" AND message stands ONCE.
    _connect(env, address=ADDR_A, read_from=None)
    env.box.newest_error = KeyRefused()
    r_kr = owner.post(ADMIN_MAIL_PREVIEW, follow=True)
    h_kr = r_kr.content.decode()
    kr_text = "Gmail cần kết nối lại nên chưa đọc được thư mới."
    assert h_kr.count(kr_text) == 1
    assert "Kết nối lại" in h_kr

    # 1b. Preview / Đọc thư ngay / Bắt đầu đọc with KEY_REFUSED or API_OFF: shown once.
    api_text = (
        "Chưa bật Gmail API: bấm “Mở trang Gmail API”, bấm Enable, đợi vài phút rồi bấm “Xem thử”."
    )
    env.box.newest_error = ApiOff()
    r_pv_api = owner.post(ADMIN_MAIL_PREVIEW, follow=True)
    assert r_pv_api.content.decode().count(api_text) == 1
    env.box.newest_error = None

    env.box.ids_since_error = KeyRefused()
    r_start_kr = owner.post(ADMIN_MAIL_START, {"read_from": "2026-12-01"}, follow=True)
    assert r_start_kr.content.decode().count(kr_text) == 1

    env.box.ids_since_error = ApiOff()
    r_read_api = owner.post(ADMIN_MAIL_READ, follow=True)
    assert r_read_api.content.decode().count(api_text) == 1
    env.box.ids_since_error = None
    MailReading.objects.update(read_from=None)

    # 1c. Reconnect/disconnect with KEY_STORE, and old-tab/stopped NotConnected: sentence once.
    env.keys.error = GmailKeyError()
    ks_text = "Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại."
    assert owner.post(ADMIN_MAIL_RECONNECT, follow=True).content.decode().count(ks_text) == 1
    assert owner.post(ADMIN_MAIL_DISCONNECT, follow=True).content.decode().count(ks_text) == 1
    env.keys.error = None

    services.disconnect()
    nc_text = "Chưa kết nối với Gmail."
    assert owner.post(ADMIN_MAIL_READ, follow=True).content.decode().count(nc_text) == 1
    assert owner.post(ADMIN_MAIL_PREVIEW, follow=True).content.decode().count(nc_text) == 1
    assert (
        owner.post(ADMIN_MAIL_START, {"read_from": "2026-12-01"}, follow=True)
        .content.decode()
        .count(nc_text)
        == 1
    )

    _connect(env, address=ADDR_A, read_from=START)
    env.box.mails = {"stop1": _card_raw("stop1", when=T0)}
    env.box.on_call = lambda where: services.disconnect() if where == "ids_since" else None
    assert owner.post(ADMIN_MAIL_READ, follow=True).content.decode().count(nc_text) == 1
    env.box.on_call = None
    _connect(env, address=ADDR_A, read_from=None)

    # 2. Preview succeeds after API_OFF -> clears red banner immediately on the 200 response.
    MailReading.objects.update(problem=MailReadingProblem.API_OFF)
    env.box.newest_error = None
    env.box.mails = {"pv1": _card_raw("pv1", when=T0, payee="PREVIEW OK")}
    r_ok = owner.post(ADMIN_MAIL_PREVIEW)
    assert r_ok.status_code == 200
    h_ok = r_ok.content.decode()
    assert "Chưa bật Gmail API" not in h_ok
    assert "PREVIEW OK" in h_ok

    # 3. Pagination links on preview answer start with ADMIN_MAIL (so ?p=2 never hits /preview/).
    raws = [
        _card_raw(f"sk{i:03d}", when=T0 - timedelta(minutes=110 - i), payee=f"SKIP {i:03d}")
        for i in range(105)
    ]
    services.take_mails(raws, mailbox=services.mailbox_of(ADDR_A), now=T0)
    for mail in BankMail.objects.filter(message_id__startswith="sk"):
        services.skip_mail(mail.pk, mode=PrivacyMode.PUBLIC)
    r_pv_pages = owner.post(ADMIN_MAIL_PREVIEW)
    assert r_pv_pages.status_code == 200
    assert f'href="{ADMIN_MAIL}?p=2"' in r_pv_pages.content.decode()

    # 4. Preview NoAnswer and unexpected error use non-15-min texts.
    env.box.newest_error = NoAnswer()
    r_na = owner.post(ADMIN_MAIL_PREVIEW, follow=True)
    assert "Không kết nối được với Gmail. Thử lại sau vài phút." in r_na.content.decode()

    env.box.newest_error = RuntimeError("CANARY-PV-BOOM")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        r_un = owner.post(ADMIN_MAIL_PREVIEW, follow=True)
    assert "App gặp lỗi khi đọc thư. Thử lại sau vài phút." in r_un.content.decode()
    assert "CANARY-PV-BOOM" not in caplog.text
    assert "RuntimeError" in caplog.text
    env.box.newest_error = None

    # 5. Callback refused messages by state, and success with problem left -> only "Đã kết nối."
    # 5a. Connected with NONE, API_OFF, NO_ANSWER, UNEXPECTED -> info "vẫn đang kết nối".
    for problem in (
        MailReadingProblem.NONE,
        MailReadingProblem.API_OFF,
        MailReadingProblem.NO_ANSWER,
        MailReadingProblem.UNEXPECTED,
    ):
        MailReading.objects.update(problem=problem)
        r_info = owner.get(f"{CALLBACK_PATH}?state=expired", follow=True)
        msgs = list(r_info.context["messages"])
        assert any(
            m.level == 20 and m.message == "Gmail vẫn đang kết nối, không cần làm lại."
            for m in msgs
        ), problem

    # 5b. Connected with KEY_REFUSED or WRONG_MAILBOX -> error naming "Kết nối lại".
    reconnect_refused = (
        "Chưa kết nối: bạn chưa cho phép hoặc trang đã hết hạn. Bấm “Kết nối lại” lần nữa."
    )
    for problem in (MailReadingProblem.KEY_REFUSED, MailReadingProblem.WRONG_MAILBOX):
        MailReading.objects.update(problem=problem)
        r_rc_ref = owner.get(f"{CALLBACK_PATH}?state=expired", follow=True)
        msgs = list(r_rc_ref.context["messages"])
        assert any(m.level == 40 and m.message == reconnect_refused for m in msgs), problem

    # 5c. Connected with CLIENT_GONE -> error naming "Kết nối với Gmail".
    MailReading.objects.update(problem=MailReadingProblem.CLIENT_GONE)
    r_gone_ref = owner.get(f"{CALLBACK_PATH}?state=expired", follow=True)
    msgs_gone = list(r_gone_ref.context["messages"])
    assert any(
        m.level == 40
        and m.message
        == "Chưa kết nối: bạn chưa cho phép hoặc trang đã hết hạn. Bấm “Kết nối với Gmail” lần nữa."
        for m in msgs_gone
    )

    # 5d. Disconnected with client kept -> error naming "Kết nối lại".
    services.disconnect()
    r_kept = owner.get(f"{CALLBACK_PATH}?state=expired", follow=True)
    assert reconnect_refused in r_kept.content.decode()

    # 5c. Success with API_OFF left -> only "Đã kết nối."
    env.box.email_address = ApiOff()
    go_api = owner.post(ADMIN_MAIL_RECONNECT, HTTP_HOST="127.0.0.1:8765")
    st_api = parse_qs(urlsplit(go_api["Location"]).query)["state"][0]
    r_api_cb = owner.get(
        f"{CALLBACK_PATH}?state={st_api}&code=ok-api-off",
        HTTP_HOST="127.0.0.1:8765",
        follow=True,
    )
    cb_msgs = [m.message for m in r_api_cb.context["messages"]]
    assert cb_msgs == ["Đã kết nối."]
    env.box.email_address = ADDR_A

    # 6. Connect, reconnect, disconnect unexpected catch-all (type-only log + spec texts).
    env.keys.error = RuntimeError("CANARY-KEY-BOOM")
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        r_rc = owner.post(ADMIN_MAIL_RECONNECT)
        r_dc = owner.post(ADMIN_MAIL_DISCONNECT)
    env.keys.error = None
    assert r_rc.status_code == 302
    assert r_rc["Location"] == ADMIN_MAIL
    assert r_dc.status_code == 302
    assert r_dc["Location"] == ADMIN_MAIL
    after_boom = owner.get(ADMIN_MAIL).content.decode()
    assert "Không kết nối được với Gmail. Thử lại sau vài phút." in after_boom
    assert "Chưa ngắt được kết nối. Thử lại sau vài phút." in after_boom
    assert "CANARY-KEY-BOOM" not in caplog.text
    assert "RuntimeError" in caplog.text

    env.sign_in.on_call = lambda _where: (_ for _ in ()).throw(RuntimeError("CANARY-CONN-BOOM"))
    caplog.clear()
    with caplog.at_level(logging.WARNING):
        r_cn = owner.post(ADMIN_MAIL_CONNECT, {"client_file": _client_file()}, follow=True)
    assert "Không kết nối được với Gmail. Thử lại sau vài phút." in r_cn.content.decode()
    assert "CANARY-CONN-BOOM" not in caplog.text
    assert "RuntimeError" in caplog.text
    env.sign_in.on_call = None


# --- Development server logging filter & canary values sweep --------------------------


def test_dev_server_logging_filter_strips_callback_query_in_msg_and_args() -> None:
    server_logger = logging.getLogger("django.server")
    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = Capture()
    server_logger.addHandler(handler)
    try:
        server_logger.info(
            '"%s" %s %s',
            "GET /?state=CANARY-ST&code=CANARY-CD&scope=gmail.readonly HTTP/1.1",
            "302",
            "0",
        )
        server_logger.info('"GET /?state=CANARY-MSG-ST&code=CANARY-MSG-CD HTTP/1.1" 302 0')
        server_logger.info(
            '"%(line)s" %(status)s',
            {"line": "GET /?state=CANARY-DICT-ST&code=CANARY-DICT-CD HTTP/1.1", "status": "302"},
        )
        server_logger.info(
            '"%s" %s %s',
            "GET /admin/finance/ledgerentry/mail/?p=2 HTTP/1.1",
            "200",
            "1234",
        )
    finally:
        server_logger.removeHandler(handler)

    formatted = [rec.getMessage() for rec in records]
    assert formatted[0] == '"GET / HTTP/1.1" 302 0'
    assert formatted[1] == '"GET / HTTP/1.1" 302 0'
    assert formatted[2] == '"GET / HTTP/1.1" 302'
    assert formatted[3] == '"GET /admin/finance/ledgerentry/mail/?p=2 HTTP/1.1" 200 1234'
    joined = "\n".join(formatted)
    for secret in (
        "CANARY-ST",
        "CANARY-CD",
        "CANARY-MSG-ST",
        "CANARY-MSG-CD",
        "CANARY-DICT-ST",
        "CANARY-DICT-CD",
    ):
        assert secret not in joined


def test_secret_canaries_and_gmail_address_isolation(
    owner: Client, env: _GmailEnv, caplog: pytest.LogCaptureFixture
) -> None:
    canary_client_id = "CANARY-CLIENT-ID-7711"
    canary_client_secret = "CANARY-CLIENT-SECRET-7722"
    canary_code = "CANARY-OAUTH-CODE-7733"
    canary_access = "CANARY-ACCESS-TOK-7744"
    canary_refresh = "CANARY-REFRESH-TOK-7755"
    canary_addr = "canary-mailbox-7766@gmail.example"
    canary_preview_payee = "CANARY-PREVIEW-PAYEE-7777"
    canary_read_payee = "CANARY-READ-PAYEE-7788"

    env.sign_in.exchange_result = TokenAnswer(
        access_token=canary_access,
        refresh_token=canary_refresh,
        scopes=frozenset({GMAIL_READONLY_SCOPE}),
    )
    env.box.email_address = canary_addr

    with caplog.at_level(logging.DEBUG):
        go = owner.post(
            ADMIN_MAIL_CONNECT,
            {"client_file": _client_file(canary_client_id, canary_client_secret)},
            HTTP_HOST="127.0.0.1:8765",
        )
        assert go.status_code == 302
        state = parse_qs(urlsplit(go["Location"]).query)["state"][0]
        assert canary_client_secret not in go["Location"]

        cb = owner.get(
            f"{CALLBACK_PATH}?state={state}&code={canary_code}",
            HTTP_HOST="127.0.0.1:8765",
        )
        assert cb.status_code == 302
        assert cb["Location"] == ADMIN_MAIL
        assert env.sign_in.exchange_calls
        canary_verifier = env.sign_in.exchange_calls[0][2]

        # Also trigger a failing callback with canary secrets in query & exception.
        go_fail = owner.post(ADMIN_MAIL_RECONNECT, HTTP_HOST="127.0.0.1:8765")
        state_fail = parse_qs(urlsplit(go_fail["Location"]).query)["state"][0]
        env.sign_in.exchange_result = RuntimeError(
            f"boom {canary_code} {canary_verifier} {canary_refresh} {canary_client_secret}"
        )
        cb_fail = owner.get(
            f"{CALLBACK_PATH}?state={state_fail}&code={canary_code}",
            HTTP_HOST="127.0.0.1:8765",
        )
        assert cb_fail.status_code == 302
        assert cb_fail["Location"] == ADMIN_MAIL

        # Preview with a canary payee (nothing saved, payee never logged).
        env.box.mails = {"pcan1": _card_raw("pcan1", when=T0, payee=canary_preview_payee)}
        preview_resp = owner.post(ADMIN_MAIL_PREVIEW)
        assert preview_resp.status_code == 200
        assert canary_preview_payee in preview_resp.content.decode()

        # Read a mail with a canary payee so every page has live state.
        env.box.mails = {"c1": _card_raw("c1", when=T0, payee=canary_read_payee)}
        owner.post(ADMIN_MAIL_START, {"read_from": "2026-12-01"})

        # Check every page, callback answer, preview answer, and API response.
        pages = {
            "cb": cb,
            "cb_fail": cb_fail,
            ADMIN_MAIL_PREVIEW: preview_resp,
            ADMIN_HOME: owner.get(ADMIN_HOME),
            ADMIN_LEDGER: owner.get(ADMIN_LEDGER),
            ADMIN_REVIEW: owner.get(ADMIN_REVIEW),
            ADMIN_MAIL: owner.get(ADMIN_MAIL),
            API_BANK_MAIL: owner.get(API_BANK_MAIL),
            API_BANK_MAIL_READ: owner.post(API_BANK_MAIL_READ),
        }

    secrets = (
        state,
        state_fail,
        canary_code,
        canary_verifier,
        canary_access,
        canary_refresh,
        canary_client_id,
        canary_client_secret,
    )
    for url, resp in pages.items():
        text = resp.content.decode()
        headers_blob = "\n".join(f"{k}: {v}" for k, v in resp.items())
        cookies_blob = resp.cookies.output()
        for secret in secrets:
            assert secret not in text, f"{secret} leaked in body of {url}"
            assert secret not in headers_blob, f"{secret} leaked in headers of {url}"
            assert secret not in cookies_blob, f"{secret} leaked in cookies of {url}"
        if url in (ADMIN_MAIL, ADMIN_MAIL_PREVIEW):
            assert canary_addr in text
        else:
            assert canary_addr not in text, f"Gmail address leaked in body of {url}"
            assert canary_addr not in headers_blob, f"Gmail address leaked in headers of {url}"
            assert canary_addr not in cookies_blob, f"Gmail address leaked in cookies of {url}"

    # Logs must carry none of the secrets, Gmail address, or payees from preview or read.
    for secret in (*secrets, canary_addr, canary_preview_payee, canary_read_payee):
        assert secret not in caplog.text
