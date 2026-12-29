"""Service tests for Gmail sign-in, reading window, mailbox checks, state, timer and canaries."""

from __future__ import annotations

import base64
import gzip
import logging
import sqlite3
from contextlib import closing
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from hashlib import sha256
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from zoneinfo import ZoneInfo

import pytest
from django.db import DatabaseError, connection
from pytest_django.fixtures import Settings

from apps.finance import adapters, services
from apps.finance.adapters import (
    GMAIL_READONLY_SCOPE,
    ApiOff,
    ClientGone,
    GmailKeyError,
    KeyRefused,
    NoAnswer,
    NotFound,
    OAuthClient,
    RawMail,
    StoredGmailKey,
    TokenAnswer,
)
from apps.finance.models import (
    BankMail,
    BankMailKind,
    LedgerEntry,
    MailProblem,
    MailReading,
    MailReadingProblem,
    MailState,
)
from apps.finance.tests.factories import make_category, make_wallet
from apps.finance.tests.gmail_fakes import FakeGmailKeys, FakeGoogleSignIn, FakeMailBox
from apps.finance.tests.mail_samples import advertising_mail, mb_card_mail, momo_mail
from apps.sync import adapters as sync_adapters
from apps.sync import hooks
from apps.sync import services as sync_services
from apps.sync.tests.fakes import FakeKeys as FakeSyncKeys
from apps.sync.timer import SyncTimer
from apps.vault import services as vault_services
from apps.vault.models import SyncChange
from shared.privacy import PrivacyMode

VN = ZoneInfo("Asia/Ho_Chi_Minh")
T0 = datetime(2026, 12, 29, 3, 0, tzinfo=UTC)  # 2026-12-29 10:00 Vietnam time
CLIENT_A = OAuthClient("client-id-a", "client-secret-a")
CLIENT_B = OAuthClient("client-id-b", "client-secret-b")
REDIRECT = "http://127.0.0.1:8765/admin/finance/ledgerentry/mail/callback/"
ADDR_A = "bank-a@gmail.example"
ADDR_B = "bank-b@gmail.example"
ADDR_C = "bank-c@gmail.example"


@dataclass
class GmailEnv:
    keys: FakeGmailKeys
    sign_in: FakeGoogleSignIn
    box: FakeMailBox


@pytest.fixture
def gmail_env(monkeypatch: pytest.MonkeyPatch) -> GmailEnv:
    """Install in-memory fakes for all three Gmail adapters and assert no Google call runs
    inside a database transaction opened by our code."""
    baseline_depth = len(connection.atomic_blocks)

    def forbid_in_tx(where: str) -> None:
        assert len(connection.atomic_blocks) <= baseline_depth, (
            f"Google call {where} ran inside a DB transaction"
        )

    keys = FakeGmailKeys()
    sign_in = FakeGoogleSignIn(on_call=forbid_in_tx)
    box = FakeMailBox(email_address=ADDR_A, on_call=forbid_in_tx)
    monkeypatch.setattr(adapters, "gmail_keys", lambda: keys)
    monkeypatch.setattr(adapters, "google_sign_in", lambda: sign_in)
    monkeypatch.setattr(
        adapters,
        "mail_box",
        lambda client, refresh_token, *, access_token="", sign_in=None: box,
    )
    return GmailEnv(keys=keys, sign_in=sign_in, box=box)


def _connect(env: GmailEnv, *, address: str = ADDR_A, now: datetime = T0) -> None:
    env.box.email_address = address
    env.keys.set(
        StoredGmailKey(
            client_id=CLIENT_A.client_id,
            client_secret=CLIENT_A.client_secret,
            refresh_token="rt-active",
            address=address,
        )
    )
    MailReading.objects.update_or_create(
        pk=MailReading.objects.values_list("pk", flat=True).first()
        or MailReading._meta.pk.get_default(),
        defaults={"connected_at": now, "problem": MailReadingProblem.NONE, "failing_since": None},
    )


def _card_raw(mid: str, *, when: datetime, payee: str = "SHOP TEST") -> RawMail:
    local = when.astimezone(VN)
    return RawMail(
        message_id=mid,
        sent_at=when,
        data=mb_card_mail(occurred=local.strftime("%Y-%m-%d %H:%M:%S"), payee=payee),
    )


# --- Window rules ---------------------------------------------------------------------


@pytest.mark.django_db
def test_window_earlier_day_after_complete_run_reads_older_mails(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    gmail_env.box.filter_by_day = True
    old_mail = _card_raw("m1", when=datetime(2026, 12, 10, 2, 0, tzinfo=UTC))
    new_mail = _card_raw("m2", when=datetime(2026, 12, 28, 2, 0, tzinfo=UTC))
    gmail_env.box.mails = {"m1": old_mail, "m2": new_mail}

    first = services.start_reading(date(2026, 12, 25), now=T0)
    assert (first.entered, first.waiting, first.has_more) == (0, 1, False)
    assert list(BankMail.objects.values_list("message_id", flat=True)) == ["m2"]
    assert MailReading.objects.get().complete_at == T0

    # Choosing an earlier day empties complete_at and reads the older mail.
    second = services.start_reading(date(2026, 12, 1), now=T0 + timedelta(minutes=5))
    assert (second.entered, second.waiting, second.has_more) == (0, 1, False)
    assert gmail_env.box.since_calls == [date(2026, 12, 25), date(2026, 12, 1)]
    assert set(BankMail.objects.values_list("message_id", flat=True)) == {"m1", "m2"}


@pytest.mark.django_db
def test_window_ignores_complete_at_in_the_future(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    future_complete = T0 + timedelta(days=30)
    MailReading.objects.update(
        read_from=date(2026, 12, 1),
        complete_at=future_complete,
        complete_mailbox=services.mailbox_of(ADDR_A),
    )
    # Run fails after clearing the future complete_at: complete_at is forgotten in DB.
    gmail_env.box.ids_since_error = NoAnswer()
    with pytest.raises(NoAnswer):
        services.read_new_mails(now=T0)
    row = MailReading.objects.get()
    assert row.complete_at is None
    assert row.complete_mailbox == ""

    # Once time passes the old future timestamp, the next run still reads from read_from.
    gmail_env.box.ids_since_error = None
    gmail_env.box.mails = {"m1": _card_raw("m1", when=datetime(2026, 12, 5, 2, 0, tzinfo=UTC))}
    later = future_complete + timedelta(days=5)
    services.read_new_mails(now=later)
    assert gmail_env.box.since_calls == [date(2026, 12, 1), date(2026, 12, 1)]
    assert MailReading.objects.get().complete_at == later


@pytest.mark.django_db
def test_clock_ahead_read_from_in_future_counts_as_no_day_chosen(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    MailReading.objects.update(read_from=date(2026, 12, 30))  # tomorrow in VN time

    with pytest.raises(services.NoReadFromDate):
        services.read_new_mails(now=T0)
    assert gmail_env.box.since_calls == []

    state = services.connection_state(now=T0)
    assert state.connected is True
    assert state.needs_day is True
    assert state.read_from is None
    assert state.home_message == "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."
    assert state.page_message == "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."


@pytest.mark.django_db
def test_window_reconnecting_after_two_months_reads_from_week_before_last_complete(
    gmail_env: GmailEnv,
) -> None:
    oct1 = datetime(2026, 10, 1, 3, 0, tzinfo=UTC)
    _connect(gmail_env, now=oct1)
    services.start_reading(date(2026, 9, 1), now=oct1)
    assert MailReading.objects.get().complete_at == oct1

    services.disconnect()
    dec1 = datetime(2026, 12, 1, 3, 0, tzinfo=UTC)
    # Reconnect using the stored client values (no new file needed).
    url = services.start_sign_in(session_key="sess-1", redirect=REDIRECT, client=None, now=dec1)
    state = parse_qs(urlsplit(url).query)["state"][0]
    services.finish_sign_in(session_key="sess-1", query={"state": state, "code": "c1"}, now=dec1)

    # Reconnecting the SAME mailbox goes on from a week before complete_at.
    assert MailReading.objects.get().complete_mailbox == services.mailbox_of(ADDR_A)
    services.read_new_mails(now=dec1)
    assert gmail_env.box.since_calls[-1] == date(2026, 9, 24)


@pytest.mark.django_db
def test_window_complete_run_belongs_to_its_mailbox(gmail_env: GmailEnv) -> None:
    # Owner connects a wrong Gmail that only has advertising, reads 3 months back.
    _connect(gmail_env, address=ADDR_B)
    gmail_env.box.mails = {"ad1": RawMail("ad1", T0, advertising_mail())}
    services.start_reading(date(2026, 9, 29), now=T0)
    row = MailReading.objects.get()
    assert row.complete_at == T0
    assert row.complete_mailbox == services.mailbox_of(ADDR_B)

    # Disconnect and connect the right Gmail: complete_at of ADDR_B does not skip 3 months.
    services.disconnect()
    gmail_env.box.email_address = ADDR_A
    gmail_env.box.mails = {
        "real1": _card_raw("real1", when=datetime(2026, 10, 5, 2, 0, tzinfo=UTC))
    }
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=None, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)

    services.read_new_mails(now=T0 + timedelta(minutes=15))
    assert gmail_env.box.since_calls[-1] == date(2026, 9, 29)
    assert BankMail.objects.filter(message_id="real1").exists()
    assert MailReading.objects.get().complete_mailbox == services.mailbox_of(ADDR_A)


@pytest.mark.django_db
def test_window_today_chosen_and_second_run_never_goes_before_read_from(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env)
    today = date(2026, 12, 29)
    services.start_reading(today, now=T0)
    services.read_new_mails(now=T0 + timedelta(minutes=15))
    assert gmail_env.box.since_calls == [today, today]


@pytest.mark.django_db
def test_window_includes_mail_at_0030_vietnam_time_on_first_day(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    gmail_env.box.filter_by_day = True
    # 00:30 Vietnam time on 25/12/2026 is 17:30 UTC on 24/12/2026.
    early_vn = datetime(2026, 12, 25, 0, 30, tzinfo=VN).astimezone(UTC)
    gmail_env.box.mails = {"early1": _card_raw("early1", when=early_vn)}

    res = services.start_reading(date(2026, 12, 25), now=T0)
    assert (res.entered, res.waiting) == (0, 1)
    assert BankMail.objects.filter(message_id="early1").exists()


@pytest.mark.django_db
def test_window_201st_mail_older_than_a_week_still_comes_on_next_run(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env)
    gmail_env.box.filter_by_day = True
    # 201 mails from Nov 15 (> 1 week before T0 = Dec 29).
    old_base = datetime(2026, 11, 15, 2, 0, tzinfo=UTC)
    for idx in range(201):
        mid = f"msg{idx:03d}"
        gmail_env.box.mails[mid] = _card_raw(mid, when=old_base + timedelta(minutes=idx))

    run1 = services.start_reading(date(2026, 11, 1), now=T0)
    assert (run1.entered, run1.waiting, run1.has_more) == (0, 200, True)
    assert BankMail.objects.count() == 200
    assert MailReading.objects.get().complete_at is None
    assert MailReading.objects.get().last_ok_at == T0
    assert "Còn thư chưa đọc, app đọc tiếp sau 15 phút." in run1.message()

    run2_now = T0 + timedelta(minutes=15)
    run2 = services.read_new_mails(now=run2_now)
    assert (run2.entered, run2.waiting, run2.has_more) == (0, 1, False)
    assert gmail_env.box.since_calls == [date(2026, 11, 1), date(2026, 11, 1)]
    assert BankMail.objects.filter(message_id="msg200").exists()
    assert MailReading.objects.get().complete_at == run2_now


@pytest.mark.django_db
def test_window_first_read_of_12_months_and_bounds(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    # T0 is 2026-12-29 VN: 12 months back is 2025-12-29.
    with pytest.raises(services.InvalidReadFromDate):
        services.start_reading(date(2025, 12, 28), now=T0)
    with pytest.raises(services.InvalidReadFromDate):
        services.start_reading(date(2026, 12, 30), now=T0)

    res = services.start_reading(date(2025, 12, 29), now=T0)
    assert res.has_more is False
    assert gmail_env.box.since_calls == [date(2025, 12, 29)]
    assert MailReading.objects.get().read_from == date(2025, 12, 29)


@pytest.mark.django_db
def test_window_run_cut_in_the_middle_keeps_first_ten_and_resumes(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    for idx in range(25):
        mid = f"m{idx:02d}"
        gmail_env.box.mails[mid] = _card_raw(mid, when=T0 - timedelta(hours=30 - idx))

    gmail_env.box.mails["m12"] = NoAnswer(network=True)
    with pytest.raises(NoAnswer):
        services.start_reading(date(2026, 12, 1), now=T0)

    # First batch of 10 plus m10 & m11 from batch 2 were persisted; run is incomplete.
    assert BankMail.objects.count() == 12
    row = MailReading.objects.get()
    assert row.complete_at is None
    assert row.last_ok_at is None
    assert row.problem == MailReadingProblem.NO_ANSWER
    assert row.failing_since == T0

    # Network returns: next run drops already-stored ids and finishes the remaining 13.
    gmail_env.box.mails["m12"] = _card_raw("m12", when=T0 - timedelta(hours=18))
    gmail_env.box.raw_calls.clear()
    res = services.read_new_mails(now=T0 + timedelta(minutes=15))
    assert (res.entered, res.waiting, res.has_more) == (0, 13, False)
    assert len(gmail_env.box.raw_calls) == 13
    assert BankMail.objects.count() == 25
    row = MailReading.objects.get()
    assert row.complete_at == T0 + timedelta(minutes=15)
    assert row.problem == MailReadingProblem.NONE
    assert row.failing_since is None


# --- Mailbox rules --------------------------------------------------------------------


@pytest.mark.django_db
def test_mailbox_hash_and_wrong_mailbox_with_only_other_mails_allows_right_one(
    gmail_env: GmailEnv,
) -> None:
    assert services.mailbox_of("  Bank-A@Gmail.Example ") == sha256(ADDR_A.encode()).hexdigest()

    # Wrong mailbox only ever received "Thư khác" (advertising).
    services.take_mails(
        [RawMail("ad1", T0, advertising_mail())],
        mailbox=services.mailbox_of(ADDR_B),
        now=T0,
    )
    assert BankMail.objects.get(message_id="ad1").state == MailState.OTHER
    assert services.is_right_mailbox(ADDR_A) is True

    # Signing in with ADDR_A succeeds despite ADDR_B's "Thư khác".
    gmail_env.box.email_address = ADDR_A
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_A, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    res = services.finish_sign_in(session_key="s1", query={"state": state, "code": "ok"}, now=T0)
    assert res.address == ADDR_A


@pytest.mark.django_db
def test_mailbox_wrong_one_beside_payments_and_machine_with_synced_mails_only(
    gmail_env: GmailEnv,
) -> None:
    # Machine never connected Gmail; it only has a payment mail (e.g. received by sync).
    services.take_mails(
        [_card_raw("sync1", when=T0)],
        mailbox=services.mailbox_of(ADDR_A),
        now=T0,
    )
    assert gmail_env.keys.get() is None
    assert services.is_right_mailbox(ADDR_A) is True
    assert services.is_right_mailbox(ADDR_B) is False

    # Signing in with ADDR_B is refused and leaves key store empty.
    gmail_env.box.email_address = ADDR_B
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_A, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    with pytest.raises(services.WrongMailbox):
        services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)
    assert gmail_env.keys.get() is None

    # Even if ADDR_B were somehow already in the key store, reading and preview refuse it.
    _connect(gmail_env, address=ADDR_B)
    MailReading.objects.update(read_from=date(2026, 12, 1))
    with pytest.raises(services.WrongMailbox):
        services.read_new_mails(now=T0)
    assert MailReading.objects.get().problem == MailReadingProblem.WRONG_MAILBOX
    with pytest.raises(services.WrongMailbox):
        services.preview(now=T0)


@pytest.mark.django_db
def test_mailbox_two_fingerprints_after_sync_both_accepted_third_refused() -> None:
    services.take_mails([_card_raw("fromA", when=T0)], mailbox=services.mailbox_of(ADDR_A), now=T0)
    services.take_mails([_card_raw("fromB", when=T0)], mailbox=services.mailbox_of(ADDR_B), now=T0)
    assert services.is_right_mailbox(ADDR_A) is True
    assert services.is_right_mailbox(ADDR_B) is True
    assert services.is_right_mailbox(ADDR_C) is False


# --- One bad mail rules ---------------------------------------------------------------


@pytest.mark.django_db
def test_one_mail_gone_and_too_large_through_take_mails(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    gmail_env.box.mails = {
        "m1": NotFound(),
        "m2": RawMail("m2", T0 - timedelta(hours=1), b""),  # > 25 MB fallback
        "m3": _card_raw("m3", when=T0),
    }
    res = services.start_reading(date(2026, 12, 1), now=T0)
    assert (res.entered, res.waiting, res.has_more) == (0, 2, False)
    assert not BankMail.objects.filter(message_id="m1").exists()
    big = BankMail.objects.get(message_id="m2")
    assert big.kind == BankMailKind.UNKNOWN
    assert big.problem == MailProblem.CHECK_FAILED
    assert big.state == MailState.WAITING
    assert BankMail.objects.filter(message_id="m3").exists()
    assert MailReading.objects.get().complete_at == T0


@pytest.mark.django_db
def test_one_mail_500_passes_over_retries_next_run_and_counts_as_failed(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env)
    gmail_env.box.mails = {
        "m1": _card_raw("m1", when=T0 - timedelta(hours=3)),
        "m2": NoAnswer(),  # single 500
        "m3": _card_raw("m3", when=T0 - timedelta(hours=1)),
    }
    with pytest.raises(NoAnswer):
        services.start_reading(date(2026, 12, 1), now=T0)

    # m1 and m3 came; m2 did not; run counts as failed and incomplete.
    assert set(BankMail.objects.values_list("message_id", flat=True)) == {"m1", "m3"}
    row = MailReading.objects.get()
    assert row.complete_at is None
    assert row.last_ok_at is None
    assert row.failing_since == T0
    assert row.problem == MailReadingProblem.NO_ANSWER

    # Next run retries m2 and completes.
    gmail_env.box.mails["m2"] = _card_raw("m2", when=T0 - timedelta(hours=2))
    t1 = T0 + timedelta(minutes=15)
    res = services.read_new_mails(now=t1)
    assert (res.entered, res.waiting, res.has_more) == (0, 1, False)
    assert set(BankMail.objects.values_list("message_id", flat=True)) == {"m1", "m2", "m3"}
    row = MailReading.objects.get()
    assert row.complete_at == t1
    assert row.last_ok_at == t1
    assert row.failing_since is None
    assert row.problem == MailReadingProblem.NONE


@pytest.mark.django_db
def test_500_on_two_mails_in_a_row_ends_the_run(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    gmail_env.box.mails = {
        "m1": _card_raw("m1", when=T0 - timedelta(hours=4)),
        "m2": NoAnswer(),
        "m3": NoAnswer(),
        "m4": _card_raw("m4", when=T0 - timedelta(hours=1)),
    }
    with pytest.raises(NoAnswer):
        services.start_reading(date(2026, 12, 1), now=T0)

    assert gmail_env.box.raw_calls == ["m1", "m2", "m3"]
    assert list(BankMail.objects.values_list("message_id", flat=True)) == ["m1"]
    row = MailReading.objects.get()
    assert row.problem == MailReadingProblem.NO_ANSWER
    assert row.complete_at is None


# --- Sign-in rules --------------------------------------------------------------------


@pytest.mark.django_db
def test_sign_in_state_wrong_used_old_and_other_session_and_pkce_s256(
    gmail_env: GmailEnv,
) -> None:
    url = services.start_sign_in(session_key="sess-a", redirect=REDIRECT, client=CLIENT_A, now=T0)
    query = parse_qs(urlsplit(url).query)
    state = query["state"][0]
    challenge = query["code_challenge"][0]
    assert len(state) >= 43  # 32 random bytes base64url

    # Wrong state, non-ASCII state and another session's state are refused without breaking attempt.
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(
            session_key="sess-a", query={"state": "wrong", "code": "c1"}, now=T0
        )
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="sess-a", query={"state": "é", "code": "c1"}, now=T0)
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="sess-b", query={"state": state, "code": "c1"}, now=T0)

    # Succeeds right before 10 minutes and passes matching PKCE verifier.
    res = services.finish_sign_in(
        session_key="sess-a",
        query={"state": state, "code": "c1"},
        now=T0 + timedelta(minutes=9, seconds=59),
    )
    assert res.address == ADDR_A
    [(_, _, verifier, _)] = gmail_env.sign_in.exchange_calls
    expected_challenge = (
        base64.urlsafe_b64encode(sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert challenge == expected_challenge

    # Reusing the same state is refused (works once).
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(
            session_key="sess-a",
            query={"state": state, "code": "c1"},
            now=T0 + timedelta(minutes=9, seconds=59),
        )

    # Attempt older than 10 minutes is refused.
    url2 = services.start_sign_in(session_key="sess-a", redirect=REDIRECT, client=CLIENT_A, now=T0)
    state2 = parse_qs(urlsplit(url2).query)["state"][0]
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(
            session_key="sess-a",
            query={"state": state2, "code": "c2"},
            now=T0 + timedelta(minutes=10),
        )


@pytest.mark.django_db
def test_sign_in_refuses_localhost_redirect_access_denied_missing_refresh_and_missing_scope(
    gmail_env: GmailEnv,
) -> None:
    with pytest.raises(services.SignInRefused):
        services.start_sign_in(
            session_key="s1",
            redirect="http://localhost:8765/callback",
            client=CLIENT_A,
            now=T0,
        )

    # error=access_denied
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_A, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(
            session_key="s1", query={"state": state, "error": "access_denied"}, now=T0
        )
    assert gmail_env.keys.get() is None

    # No refresh token
    gmail_env.sign_in.exchange_result = TokenAnswer(
        access_token="at", refresh_token="", scopes=frozenset({GMAIL_READONLY_SCOPE})
    )
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_A, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)
    assert gmail_env.keys.get() is None

    # Scope missing
    gmail_env.sign_in.exchange_result = TokenAnswer(
        access_token="at", refresh_token="rt", scopes=frozenset({"openid"})
    )
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_A, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)
    assert gmail_env.keys.get() is None


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "expected_problem"),
    [
        (ApiOff(), MailReadingProblem.API_OFF),
        (NoAnswer(), MailReadingProblem.NO_ANSWER),
    ],
)
def test_sign_in_keeps_key_when_api_off_or_no_answer_on_address_then_works_when_enabled(
    gmail_env: GmailEnv,
    error: Exception,
    expected_problem: MailReadingProblem,
) -> None:
    gmail_env.box.email_address = error
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_A, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    res = services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)
    assert res.address == ""
    assert res.problem == expected_problem
    stored = gmail_env.keys.get()
    assert stored == StoredGmailKey(
        client_id=CLIENT_A.client_id,
        client_secret=CLIENT_A.client_secret,
        refresh_token="fake-refresh-token",
        address="",
    )

    # API turned on: first check with wrong mailbox beside payments refuses preview & read.
    services.take_mails([_card_raw("p1", when=T0)], mailbox=services.mailbox_of(ADDR_A), now=T0)
    gmail_env.box.email_address = ADDR_B
    with pytest.raises(services.WrongMailbox):
        services.preview(now=T0)
    with pytest.raises(services.WrongMailbox):
        services.start_reading(date(2026, 12, 1), now=T0)
    assert gmail_env.keys.get() == stored  # wrong address not saved

    # Right mailbox: preview clears problem, saves no key/mail, then read saves address.
    gmail_env.box.email_address = ADDR_A
    gmail_env.box.mails = {"m1": _card_raw("m1", when=T0)}
    shown = services.preview(now=T0)
    assert shown.address == ADDR_A
    assert len(shown.mails) == 1
    assert gmail_env.keys.get() == stored  # preview wrote nothing to keys
    assert MailReading.objects.get().problem == MailReadingProblem.NONE

    read_res = services.start_reading(date(2026, 12, 1), now=T0 + timedelta(minutes=5))
    assert (read_res.entered, read_res.waiting) == (0, 1)
    assert gmail_env.keys.get() == StoredGmailKey(
        client_id=CLIENT_A.client_id,
        client_secret=CLIENT_A.client_secret,
        refresh_token="fake-refresh-token",
        address=ADDR_A,
    )
    assert MailReading.objects.get().problem == MailReadingProblem.NONE


@pytest.mark.django_db
def test_sign_in_refused_code_or_wrong_mailbox_leaves_existing_key_untouched_and_another_client(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env, address=ADDR_A)
    original_key = gmail_env.keys.get()
    services.take_mails([_card_raw("p1", when=T0)], mailbox=services.mailbox_of(ADDR_A), now=T0)

    # Refused code with another client becomes SignInRefused and leaves the key in use untouched.
    gmail_env.sign_in.exchange_result = KeyRefused()
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_B, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    assert gmail_env.keys.get() == original_key  # new client waits in memory only
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="s1", query={"state": state, "code": "bad"}, now=T0)
    assert gmail_env.keys.get() == original_key

    # NoAnswer during exchange uses the sign-in-specific text (no auto-retry) and leaves key as is.
    gmail_env.sign_in.exchange_result = NoAnswer()
    url_net = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_B, now=T0)
    state_net = parse_qs(urlsplit(url_net).query)["state"][0]
    with pytest.raises(services.SignInNoAnswer) as exc_net:
        services.finish_sign_in(session_key="s1", query={"state": state_net, "code": "c"}, now=T0)
    assert exc_net.value.public_message == "Không kết nối được với Gmail. Thử lại sau vài phút."
    assert gmail_env.keys.get() == original_key

    # Another mailbox with another client also leaves the key in use untouched.
    gmail_env.sign_in.exchange_result = TokenAnswer(
        access_token="at-b", refresh_token="rt-b", scopes=frozenset({GMAIL_READONLY_SCOPE})
    )
    gmail_env.box.email_address = ADDR_B
    url2 = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_B, now=T0)
    state2 = parse_qs(urlsplit(url2).query)["state"][0]
    with pytest.raises(services.WrongMailbox):
        services.finish_sign_in(session_key="s1", query={"state": state2, "code": "ok"}, now=T0)
    assert gmail_env.keys.get() == original_key

    # Right mailbox with another client switches cleanly to CLIENT_B.
    gmail_env.box.email_address = ADDR_A
    url3 = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_B, now=T0)
    state3 = parse_qs(urlsplit(url3).query)["state"][0]
    services.finish_sign_in(session_key="s1", query={"state": state3, "code": "ok"}, now=T0)
    assert gmail_env.keys.get() == StoredGmailKey(
        client_id=CLIENT_B.client_id,
        client_secret=CLIENT_B.client_secret,
        refresh_token="rt-b",
        address=ADDR_A,
    )


@pytest.mark.django_db
def test_disconnect_ends_attempt_keeps_client_and_window_and_is_idempotent(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env)
    services.start_reading(date(2026, 12, 1), now=T0)
    MailReading.objects.update(problem=MailReadingProblem.NO_ANSWER, failing_since=T0)

    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_B, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]

    services.disconnect()
    services.disconnect()  # twice is fine

    # Pending sign-in attempt was ended.
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)

    # Client values stay; refresh token and address gone.
    assert gmail_env.keys.get() == StoredGmailKey(
        client_id=CLIENT_A.client_id,
        client_secret=CLIENT_A.client_secret,
        refresh_token="",
        address="",
    )
    row = MailReading.objects.get()
    assert row.read_from == date(2026, 12, 1)
    assert row.complete_at == T0
    assert row.problem == MailReadingProblem.NONE
    assert row.failing_since is None


# --- Error recovery & connection_state ------------------------------------------------


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "expected_problem"),
    [
        (KeyRefused(), MailReadingProblem.KEY_REFUSED),
        (ClientGone(), MailReadingProblem.CLIENT_GONE),
        (ApiOff(), MailReadingProblem.API_OFF),
        (NoAnswer(), MailReadingProblem.NO_ANSWER),
    ],
)
def test_read_records_every_error_kind_and_next_run_recovers(
    gmail_env: GmailEnv, error: Exception, expected_problem: MailReadingProblem
) -> None:
    _connect(gmail_env)
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.ids_since_error = error

    with pytest.raises(type(error)):
        services.read_new_mails(now=T0)
    row = MailReading.objects.get()
    assert row.problem == expected_problem
    assert row.failing_since == T0

    # Next run works and clears the problem.
    gmail_env.box.ids_since_error = None
    t1 = T0 + timedelta(minutes=15)
    services.read_new_mails(now=t1)
    row = MailReading.objects.get()
    assert row.problem == MailReadingProblem.NONE
    assert row.failing_since is None
    assert row.last_ok_at == t1


@pytest.mark.django_db
def test_key_store_refused_records_problem_and_next_run_works(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.keys.error = GmailKeyError()

    with pytest.raises(GmailKeyError):
        services.read_new_mails(now=T0)
    state = services.connection_state(now=T0)
    assert state.problem == MailReadingProblem.KEY_STORE
    assert (
        state.page_message
        == "Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại."
    )
    assert state.home_message == ""

    # Key store recovers on the next run.
    gmail_env.keys.error = None
    t1 = T0 + timedelta(minutes=15)
    services.read_new_mails(now=t1)
    state2 = services.connection_state(now=t1)
    assert state2.connected is True
    assert state2.problem == MailReadingProblem.NONE
    assert state2.page_message == ""
    assert state2.home_message == ""


@pytest.mark.django_db
def test_connection_state_3_days_failing_off_for_week_restored_without_day_or_key(
    gmail_env: GmailEnv,
) -> None:
    # 1. Connected, successful run on Dec 22, then failing from Dec 23.
    dec22 = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    dec23 = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)
    _connect(gmail_env, now=dec22)
    services.start_reading(date(2026, 12, 1), now=dec22)

    # Machine off for a week (Dec 22 -> Dec 29, no failing run): shows nothing.
    off_week = services.connection_state(now=dec22 + timedelta(days=7))
    assert off_week.connected is True
    assert off_week.home_message == ""
    assert off_week.page_message == ""

    # Failing from Dec 23: at 2d 23h 59m no home line; at 3d 0h 0m shows Dec 22 + last reason.
    gmail_env.box.ids_since_error = NoAnswer()
    with pytest.raises(NoAnswer):
        services.read_new_mails(now=dec23)
    before_3d = services.connection_state(now=dec23 + timedelta(days=3) - timedelta(minutes=1))
    assert before_3d.home_message == ""
    assert before_3d.page_message == "Không kết nối được với Gmail. App tự thử lại sau 15 phút."

    at_3d = services.connection_state(now=dec23 + timedelta(days=3))
    assert at_3d.home_message == "App chưa đọc được thư từ 22/12/2026."
    assert at_3d.page_message == (
        "App chưa đọc được thư từ 22/12/2026. "
        "Không kết nối được với Gmail. App tự thử lại sau 15 phút."
    )

    # Without any good run yet, 3-day message uses connected_at.
    MailReading.objects.update(last_ok_at=None, connected_at=dec22)
    at_3d_no_ok = services.connection_state(now=dec23 + timedelta(days=3))
    assert at_3d_no_ok.home_message == "App chưa đọc được thư từ 22/12/2026."

    # 2. Restored without read_from (key still in key store, no MailReading row).
    MailReading.objects.all().delete()
    no_day = services.connection_state(now=T0)
    assert no_day.connected is True
    assert no_day.needs_day is True
    assert no_day.home_message == "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."
    assert no_day.page_message == "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."

    # 3. Restored without a key while the DB row holds an old problem.
    MailReading.objects.create(
        read_from=date(2026, 12, 1),
        connected_at=dec22,
        failing_since=dec23,
        problem=MailReadingProblem.KEY_REFUSED,
    )
    gmail_env.keys.stored = None
    no_key = services.connection_state(now=T0)
    assert no_key.connected is False
    assert no_key.has_client is False
    assert no_key.problem == MailReadingProblem.NONE
    assert no_key.home_message == ""
    assert no_key.page_message == ""


@pytest.mark.django_db
def test_connection_state_immediate_home_messages_and_read_result_texts(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env)
    MailReading.objects.update(read_from=date(2026, 12, 1), problem=MailReadingProblem.KEY_REFUSED)
    refused = services.connection_state(now=T0)
    assert refused.home_message == "Gmail cần kết nối lại nên chưa đọc được thư mới."
    assert refused.page_message == refused.home_message

    MailReading.objects.update(problem=MailReadingProblem.CLIENT_GONE)
    gone = services.connection_state(now=T0)
    assert gone.home_message == "File chìa khóa này không còn dùng được: làm lại từ bước 1."
    assert gone.page_message == gone.home_message

    MailReading.objects.update(problem=MailReadingProblem.API_OFF, failing_since=T0)
    api_off = services.connection_state(now=T0)
    assert api_off.home_message == ""
    assert (
        api_off.page_message == "Chưa bật Gmail API: bấm “Mở trang Gmail API”, bấm Enable, "
        "đợi vài phút rồi bấm “Xem thử”."
    )

    assert services.ReadResult(0, 0, False).message() == "Không có thư mới."
    assert (
        services.ReadResult(4, 2, False).message()
        == "Đã đọc thư: tự ghi 4 khoản, 2 khoản chờ xem lại."
    )
    assert (
        services.ReadResult(4, 2, True).message()
        == "Đã đọc thư: tự ghi 4 khoản, 2 khoản chờ xem lại. "
        "Còn thư chưa đọc, app đọc tiếp sau 15 phút."
    )

    # Guard errors when not connected or missing read_from, and preview skips gone mails.
    assert services.ReadResult(10, 0, False, stopped=True).message() == "Chưa kết nối với Gmail."
    gmail_env.box.mails = {"gone": NotFound(), "ok": _card_raw("ok", when=T0)}
    shown = services.preview(now=T0)
    assert [item.message_id for item in shown.mails] == ["ok"]

    MailReading.objects.update(read_from=None)
    with pytest.raises(services.NoReadFromDate):
        services.read_new_mails(now=T0)

    gmail_env.keys.stored = None
    with pytest.raises(services.NotConnected):
        services.start_reading(date(2026, 12, 1), now=T0)
    with pytest.raises(services.NotConnected):
        services.read_new_mails(now=T0)
    with pytest.raises(services.NotConnected):
        services.preview(now=T0)


@pytest.mark.django_db
def test_unexpected_error_in_take_mails_is_recorded_shown_after_3_days_and_frees_lock(
    gmail_env: GmailEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.finance.services import mail_box as mail_box_mod

    dec22 = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    dec23 = datetime(2026, 12, 23, 3, 0, tzinfo=UTC)
    _connect(gmail_env, now=dec22)
    services.start_reading(date(2026, 12, 1), now=dec22)

    gmail_env.box.mails = {"m1": _card_raw("m1", when=dec23)}

    def broken_take(*args: object, **kwargs: object) -> object:
        raise RuntimeError("unexpected bug")

    monkeypatch.setattr(mail_box_mod, "take_mails", broken_take)

    with pytest.raises(RuntimeError, match="unexpected bug"):
        services.read_new_mails(now=dec23)
    state1 = services.connection_state(now=dec23)
    assert state1.problem == MailReadingProblem.UNEXPECTED
    assert state1.page_message == "App gặp lỗi khi đọc thư. App tự thử lại sau 15 phút."
    assert state1.home_message == ""

    # Lock is free again; second failing run 3 days later shows page and home messages.
    dec26 = dec23 + timedelta(days=3)
    with pytest.raises(RuntimeError, match="unexpected bug"):
        services.read_new_mails(now=dec26)
    state2 = services.connection_state(now=dec26)
    assert state2.home_message == "App chưa đọc được thư từ 22/12/2026."
    assert state2.page_message == (
        "App chưa đọc được thư từ 22/12/2026. App gặp lỗi khi đọc thư. App tự thử lại sau 15 phút."
    )

    # A failure to record the unexpected error does not hide the original error.
    def broken_record(*args: object, **kwargs: object) -> None:
        raise DatabaseError("disk locked")

    monkeypatch.setattr(mail_box_mod, "_record_failure", broken_record)
    with pytest.raises(RuntimeError, match="unexpected bug"):
        services.read_new_mails(now=dec26)


@pytest.mark.django_db
def test_key_store_refusal_never_records_or_alerts_when_unconnected_or_disconnected(
    gmail_env: GmailEnv,
) -> None:
    # 1. Machine never connected (no row): nothing recorded, home empty.
    gmail_env.keys.error = GmailKeyError()
    with pytest.raises(GmailKeyError):
        services.read_new_mails(now=T0)
    assert not MailReading.objects.exists()
    state_never = services.connection_state(now=T0 + timedelta(days=5))
    assert state_never.home_message == ""

    # 2. Machine was connected, then disconnected: key store failure changes nothing, home empty.
    gmail_env.keys.error = None
    _connect(gmail_env, now=T0)
    services.start_reading(date(2026, 12, 1), now=T0)
    services.disconnect()
    gmail_env.keys.error = GmailKeyError()
    with pytest.raises(GmailKeyError):
        services.read_new_mails(now=T0 + timedelta(minutes=15))
    row = MailReading.objects.get()
    assert row.problem == MailReadingProblem.NONE
    assert row.failing_since is None
    assert services.connection_state(now=T0 + timedelta(days=5)).home_message == ""

    # 3. Restored row (connected_at empty) with key still here: start_reading fills connected_at.
    gmail_env.keys.error = None
    gmail_env.keys.set(
        StoredGmailKey(CLIENT_A.client_id, CLIENT_A.client_secret, "rt-restored", ADDR_A)
    )
    MailReading.objects.all().delete()
    services.start_reading(date(2026, 12, 1), now=T0)
    assert MailReading.objects.get().connected_at == T0
    gmail_env.keys.error = GmailKeyError()
    with pytest.raises(GmailKeyError):
        services.read_new_mails(now=T0 + timedelta(hours=1))
    assert MailReading.objects.get().problem == MailReadingProblem.KEY_STORE
    assert (
        services.connection_state(now=T0 + timedelta(days=4)).home_message
        == "App chưa đọc được thư từ 29/12/2026."
    )


@pytest.mark.django_db
@pytest.mark.parametrize("when", ["exchange", "address"])
def test_disconnect_during_finish_sign_in_stops_storing_key(gmail_env: GmailEnv, when: str) -> None:
    _connect(gmail_env, address=ADDR_A)

    def disconnect_during(where: str) -> None:
        if where == when:
            services.disconnect()

    gmail_env.sign_in.on_call = disconnect_during
    gmail_env.box.on_call = disconnect_during
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_B, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]
    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)
    stored = gmail_env.keys.get()
    assert stored is not None
    assert stored.refresh_token == ""
    assert stored.address == ""


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "expected_problem"),
    [
        (KeyRefused(), MailReadingProblem.KEY_REFUSED),
        (ClientGone(), MailReadingProblem.CLIENT_GONE),
        (ApiOff(), MailReadingProblem.API_OFF),
    ],
)
def test_fatal_error_mid_run_in_raw_keeps_fetched_mails_records_problem_and_next_run_resumes(
    gmail_env: GmailEnv, error: Exception, expected_problem: MailReadingProblem
) -> None:
    _connect(gmail_env)
    for idx in range(15):
        mid = f"m{idx:02d}"
        gmail_env.box.mails[mid] = _card_raw(mid, when=T0 - timedelta(hours=20 - idx))
    gmail_env.box.mails["m11"] = error

    with pytest.raises(type(error)):
        services.start_reading(date(2026, 12, 1), now=T0)

    assert BankMail.objects.count() == 11
    row = MailReading.objects.get()
    assert row.problem == expected_problem
    assert row.complete_at is None

    # Next run resumes after the error is resolved and completes.
    gmail_env.box.mails["m11"] = _card_raw("m11", when=T0 - timedelta(hours=9))
    t1 = T0 + timedelta(minutes=15)
    res = services.read_new_mails(now=t1)
    assert (res.entered, res.waiting, res.has_more) == (0, 4, False)
    assert BankMail.objects.count() == 15
    assert MailReading.objects.get().complete_at == t1
    assert MailReading.objects.get().problem == MailReadingProblem.NONE


@pytest.mark.django_db
def test_disconnected_while_asking_first_address_and_key_store_refusal_saving_address(
    gmail_env: GmailEnv,
) -> None:
    # Case 1: disconnected while address() returns on first read -> stops quietly, nothing saved.
    _connect(gmail_env, address="")
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.email_address = ADDR_A
    gmail_env.box.on_call = lambda where: services.disconnect() if where == "address" else None

    res = services.read_new_mails(now=T0)
    assert res.stopped is True
    stored = gmail_env.keys.get()
    assert stored is not None
    assert stored.refresh_token == ""
    assert stored.address == ""
    assert MailReading.objects.get().problem == MailReadingProblem.NONE

    # Case 2: disconnected while address() raises ApiOff -> stops quietly, no problem recorded.
    _connect(gmail_env, address="")
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.email_address = ApiOff()
    gmail_env.box.on_call = lambda where: services.disconnect() if where == "address" else None

    res2 = services.read_new_mails(now=T0)
    assert res2.stopped is True
    assert MailReading.objects.get().problem == MailReadingProblem.NONE

    # Case 3: key store refuses when saving the newly learned address -> records KEY_STORE.
    _connect(gmail_env, address="")
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.email_address = ADDR_A
    gmail_env.box.on_call = None
    gmail_env.keys.set_error = GmailKeyError()
    with pytest.raises(GmailKeyError):
        services.read_new_mails(now=T0)
    gmail_env.keys.set_error = None
    assert MailReading.objects.get().problem == MailReadingProblem.KEY_STORE


# --- Concurrency, disconnect mid-run, preview, timer ----------------------------------


@pytest.mark.django_db
def test_two_runs_at_once_refuses_second_and_preview_still_runs_without_writing(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env)
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.mails = {"m1": _card_raw("m1", when=T0)}
    checked: list[bool] = []

    def check_while_running(mid: str) -> RawMail | None:
        if mid == "m1" and not checked:
            checked.append(True)
            with pytest.raises(services.MailReadBusy):
                services.read_new_mails(now=T0)
            with pytest.raises(services.MailReadBusy):
                services.start_reading(date(2026, 12, 1), now=T0)

            # Preview works even while a run is going, and writes nothing.
            before_sets = gmail_env.keys.set_calls
            preview = services.preview(now=T0)
            assert len(preview.mails) == 1
            assert preview.mails[0].read.payee == "SHOP TEST"
            assert BankMail.objects.count() == 0
            assert LedgerEntry.objects.count() == 0
            assert SyncChange.objects.count() == 0
            assert gmail_env.keys.set_calls == before_sets
        return None

    gmail_env.box.on_raw = check_while_running
    services.read_new_mails(now=T0)
    assert checked == [True]
    assert BankMail.objects.count() == 1
    # Lock is free again once the first run ended.
    services.read_new_mails(now=T0 + timedelta(minutes=15))


@pytest.mark.django_db
def test_disconnected_during_run_stops_quietly_before_next_ten(gmail_env: GmailEnv) -> None:
    _connect(gmail_env)
    for idx in range(25):
        mid = f"m{idx:02d}"
        gmail_env.box.mails[mid] = _card_raw(mid, when=T0 - timedelta(hours=30 - idx))

    def disconnect_after_ten(mid: str) -> RawMail | None:
        if mid == "m09":
            services.disconnect()
        return None

    gmail_env.box.on_raw = disconnect_after_ten
    res = services.start_reading(date(2026, 12, 1), now=T0)
    assert res.stopped is True
    assert len(gmail_env.box.raw_calls) == 10
    assert BankMail.objects.count() == 10
    row = MailReading.objects.get()
    assert row.problem == MailReadingProblem.NONE
    assert row.complete_at is None


@pytest.mark.django_db
def test_timer_hook_notes_empty_goes_on_when_reading_fails_and_reads_when_sync_fails(
    gmail_env: GmailEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    class FixedClock:
        def now(self) -> datetime:
            return T0

    class Stops:
        def __init__(self, rounds: int) -> None:
            self.rounds = rounds
            self.waits: list[float] = []

        def wait(self, timeout: float) -> bool:
            self.waits.append(timeout)
            return len(self.waits) >= self.rounds

    monkeypatch.setattr(vault_services, "clock", FixedClock())
    assert "bank_mail" in hooks._hooks
    assert hooks._hooks["bank_mail"].notes(mode=PrivacyMode.PUBLIC) == []
    assert hooks._hooks["bank_mail"].notes(mode=PrivacyMode.PRIVATE) == []

    # Without a connection: hook does nothing.
    SyncTimer(now=lambda: T0, stop=Stops(1)).loop()
    assert gmail_env.box.since_calls == []
    assert not MailReading.objects.exists()

    # Connected, reading fails: timer still goes on for both rounds.
    _connect(gmail_env)
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.ids_since_error = NoAnswer()
    stops_fail = Stops(2)
    SyncTimer(now=lambda: T0, stop=stops_fail).loop()
    assert len(stops_fail.waits) == 2
    assert MailReading.objects.get().problem == MailReadingProblem.NO_ANSWER

    # Sync fails, reading works: timer still reads Gmail.
    gmail_env.box.ids_since_error = None
    gmail_env.box.mails = {"aftersync1": _card_raw("aftersync1", when=T0)}

    def broken_sync(*, now: datetime) -> sync_services.SyncResult:
        raise sync_services.SyncFolderFailed

    SyncTimer(now=lambda: T0, stop=Stops(1), run=broken_sync).loop()
    assert BankMail.objects.filter(message_id="aftersync1").exists()


# --- Canary secret leak check ---------------------------------------------------------


@pytest.mark.django_db(transaction=True)
def test_secrets_stand_nowhere_in_logs_database_bundle_backup_or_repr(
    gmail_env: GmailEnv,
    tmp_path: Path,
    settings: Settings,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    data_dir = tmp_path / "data"
    drive_base = tmp_path / "drive"
    data_dir.mkdir()
    drive_base.mkdir()
    settings.DATA_DIR = data_dir
    settings.SYNC_DIR = drive_base
    sync_keys = FakeSyncKeys()
    monkeypatch.setattr(sync_adapters, "keys", sync_keys)
    vault_services.load_reference_data()

    canary_code = "CANARY-OAUTH-CODE-991"
    canary_access = "CANARY-ACCESS-TOKEN-993"
    canary_refresh = "CANARY-REFRESH-TOKEN-994"
    canary_client_id = "CANARY-CLIENT-ID-995.apps.googleusercontent.com"
    canary_client_secret = "CANARY-CLIENT-SECRET-996"
    canary_address = "canary-bank-997@gmail.example"

    client = OAuthClient(canary_client_id, canary_client_secret)
    gmail_env.sign_in.exchange_result = TokenAnswer(
        access_token=canary_access,
        refresh_token=canary_refresh,
        scopes=frozenset({GMAIL_READONLY_SCOPE}),
    )
    gmail_env.sign_in.refresh_result = canary_access
    gmail_env.box.email_address = canary_address

    wallet = make_wallet("Ví CANARY-MAIL", mail_tails="momo")
    cat = make_category("Ăn uống")
    gmail_env.box.mails = {
        "c1": RawMail("c1", T0, momo_mail(occurred="2026-12-29 09:00:00", payee="Shop Canary")),
    }

    with caplog.at_level(logging.DEBUG):
        url = services.start_sign_in(
            session_key="s-canary", redirect=REDIRECT, client=client, now=T0
        )
        state = parse_qs(urlsplit(url).query)["state"][0]
        sign_in_res = services.finish_sign_in(
            session_key="s-canary",
            query={"state": state, "code": canary_code},
            now=T0,
        )
        [(_, _, canary_verifier, _)] = gmail_env.sign_in.exchange_calls
        preview_res = services.preview(now=T0)
        gmail_env.box.mails["c2"] = NoAnswer()
        with pytest.raises(NoAnswer):
            services.start_reading(date(2026, 12, 1), now=T0)
        conn_state = services.connection_state(now=T0)

        # Enter the mail so BankMail + LedgerEntry travel into bundle & backup.
        mail_row = BankMail.objects.get(message_id="c1")
        services.enter_mail(
            mail_row.pk,
            mode=PrivacyMode.PRIVATE,
            now=T0,
            values={"flow": "expense", "wallet": wallet.pk, "category": cat.pk},
            remember=True,
        )

        sync_services.turn_on(name="desktop", now=T0)
        sync_services.sync_now(now=T0)
        backup_name = sync_services.backup_now(now=T0)

    canaries = [
        canary_code,
        canary_verifier,
        canary_access,
        canary_refresh,
        canary_client_id,
        canary_client_secret,
        canary_address,
    ]
    canaries_bytes = [c.encode("utf-8") for c in canaries]

    # 1. Logs
    for secret in canaries:
        assert secret not in caplog.text

    # 2. repr() of every dataclass holding credentials or address
    repr_blob = "\n".join(
        repr(obj)
        for obj in (
            client,
            gmail_env.keys.get(),
            gmail_env.sign_in.exchange_result,
            sign_in_res,
            preview_res,
            conn_state,
        )
    )
    for secret in canaries:
        assert secret not in repr_blob

    # 3. Every table and row of the database
    db_dump_parts: list[str] = []
    with connection.cursor() as cursor:
        cursor.execute("SELECT name FROM sqlite_master WHERE type = 'table'")
        tables = [row[0] for row in cursor.fetchall()]
        for table in tables:
            cursor.execute(f'SELECT * FROM "{table}"')  # noqa: S608 - table names from sqlite_master
            db_dump_parts.append(repr(cursor.fetchall()))
    db_dump = "\n".join(db_dump_parts)
    for secret in canaries:
        assert secret not in db_dump

    # 4. Sync bundle (both raw sealed and unsealed plaintext JSON)
    ring = sync_keys.get()
    assert ring is not None
    bundle_files = list((drive_base / "PV-Sync").glob("desktop-*.age"))
    assert bundle_files
    for bundle_file in bundle_files:
        raw_sealed = bundle_file.read_bytes()
        plaintext_bundle = gzip.decompress(sync_adapters.unseal(raw_sealed, ring))
        for secret_b in canaries_bytes:
            assert secret_b not in raw_sealed
            assert secret_b not in plaintext_bundle

    # 5. Backup (both raw sealed and unsealed plaintext SQLite bytes)
    backup_path = drive_base / "PV-Backup" / backup_name
    backup_sealed = backup_path.read_bytes()
    backup_sqlite = gzip.decompress(sync_adapters.unseal(backup_sealed, ring))
    for secret_b in canaries_bytes:
        assert secret_b not in backup_sealed
        assert secret_b not in backup_sqlite
    # Also verify the backup is a valid SQLite file and contains our BankMail.
    backup_copy = tmp_path / "unsealed.sqlite3"
    backup_copy.write_bytes(backup_sqlite)
    with closing(sqlite3.connect(backup_copy)) as db:
        assert db.execute("SELECT count(*) FROM finance_bankmail").fetchone() == (1,)


# --- Review gaps (2026-12-29) ---------------------------------------------------------


@pytest.mark.django_db
def test_finish_sign_in_reads_disconnect_generation_before_taking_attempt(
    gmail_env: GmailEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from apps.finance.services import mail_box as mail_box_mod

    _connect(gmail_env, address=ADDR_A)
    url = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=CLIENT_B, now=T0)
    state = parse_qs(urlsplit(url).query)["state"][0]

    real_lock = mail_box_mod._attempt_lock
    fired = False

    class DisconnectAfterTakingAttempt:
        def __enter__(self) -> None:
            real_lock.acquire()

        def __exit__(self, *exc: object) -> None:
            nonlocal fired
            real_lock.release()
            if not fired:
                fired = True
                services.disconnect()

    monkeypatch.setattr(mail_box_mod, "_attempt_lock", DisconnectAfterTakingAttempt())

    with pytest.raises(services.SignInRefused):
        services.finish_sign_in(session_key="s1", query={"state": state, "code": "c1"}, now=T0)

    assert fired is True
    stored = gmail_env.keys.get()
    assert stored is not None
    assert stored.refresh_token == ""
    assert stored.address == ""


@pytest.mark.django_db
def test_read_final_token_check_and_record_success_hold_key_lock_together(
    gmail_env: GmailEnv, monkeypatch: pytest.MonkeyPatch
) -> None:
    from typing import Any

    from apps.finance.services import mail_box as mail_box_mod

    _connect(gmail_env, address=ADDR_A)
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.mails = {"m1": _card_raw("m1", when=T0)}

    real_lock = mail_box_mod._key_lock
    lock_hold_id = 0
    in_lock = False

    class TrackingLock:
        def __enter__(self) -> None:
            nonlocal lock_hold_id, in_lock
            real_lock.acquire()
            lock_hold_id += 1
            in_lock = True

        def __exit__(self, *exc: object) -> None:
            nonlocal in_lock
            in_lock = False
            real_lock.release()

    monkeypatch.setattr(mail_box_mod, "_key_lock", TrackingLock())

    get_holds: list[int | None] = []
    real_get = gmail_env.keys.get

    def tracking_get() -> StoredGmailKey | None:
        get_holds.append(lock_hold_id if in_lock else None)
        return real_get()

    monkeypatch.setattr(gmail_env.keys, "get", tracking_get)

    reading_update_holds: list[int | None] = []

    def watch_sql(execute: Any, sql: str, params: Any, many: bool, context: Any) -> Any:
        if "finance_mailreading" in sql.lower() and sql.lstrip().upper().startswith("UPDATE"):
            reading_update_holds.append(lock_hold_id if in_lock else None)
        return execute(sql, params, many, context)

    with connection.execute_wrapper(watch_sql):
        services.read_new_mails(now=T0)

    # Final token check and _record_success UPDATE must happen under the exact same _key_lock hold.
    assert get_holds[-1] is not None
    assert reading_update_holds
    assert reading_update_holds[-1] == get_holds[-1]


@pytest.mark.django_db
def test_long_failure_prefix_skips_last_ok_at_or_connected_at_later_than_now(
    gmail_env: GmailEnv,
) -> None:
    _connect(gmail_env, address=ADDR_A)
    future = T0 + timedelta(days=5)
    dec20 = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
    dec25 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)

    # 1. last_ok_at in future, connected_at in past -> uses connected_at.
    MailReading.objects.update(
        read_from=date(2026, 12, 1),
        last_ok_at=future,
        connected_at=dec20,
        failing_since=dec25,
        problem=MailReadingProblem.NO_ANSWER,
    )
    st1 = services.connection_state(now=T0)
    assert st1.home_message == "App chưa đọc được thư từ 20/12/2026."

    # 2. Both last_ok_at and connected_at in future -> falls back to failing_since.
    MailReading.objects.update(last_ok_at=future, connected_at=future)
    st2 = services.connection_state(now=T0)
    assert st2.home_message == "App chưa đọc được thư từ 25/12/2026."

    # 3. last_ok_at None and connected_at in future -> falls back to failing_since.
    MailReading.objects.update(last_ok_at=None, connected_at=future)
    st3 = services.connection_state(now=T0)
    assert st3.home_message == "App chưa đọc được thư từ 25/12/2026."


# --- Round 1 review findings ----------------------------------------------------------


@pytest.mark.django_db
def test_connection_state_treats_stored_key_store_as_none_when_key_readable(
    gmail_env: GmailEnv,
) -> None:
    dec22 = datetime(2026, 12, 22, 3, 0, tzinfo=UTC)
    dec25 = datetime(2026, 12, 25, 3, 0, tzinfo=UTC)

    # Without a day: stored KEY_STORE counts as NONE so normal step 5 shows.
    _connect(gmail_env, address=ADDR_A)
    MailReading.objects.update(
        read_from=None,
        problem=MailReadingProblem.KEY_STORE,
        failing_since=dec25,
    )
    st_no_day = services.connection_state(now=T0)
    assert st_no_day.connected is True
    assert st_no_day.needs_day is True
    assert st_no_day.problem == MailReadingProblem.NONE
    assert st_no_day.page_message == "Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư."

    # With a day, < 3 days failing: stored KEY_STORE counts as NONE, no error text.
    MailReading.objects.update(
        read_from=date(2026, 12, 1),
        last_ok_at=dec22,
        failing_since=T0 - timedelta(days=2),
        problem=MailReadingProblem.KEY_STORE,
    )
    st_short = services.connection_state(now=T0)
    assert st_short.connected is True
    assert st_short.needs_day is False
    assert st_short.problem == MailReadingProblem.NONE
    assert st_short.page_message == ""
    assert st_short.home_message == ""

    # With a day, >= 3 days failing: problem is NONE, 3-day prefix stays.
    MailReading.objects.update(failing_since=dec25)
    st_3d = services.connection_state(now=T0)
    assert st_3d.problem == MailReadingProblem.NONE
    assert st_3d.page_message == "App chưa đọc được thư từ 22/12/2026."
    assert st_3d.home_message == "App chưa đọc được thư từ 22/12/2026."


@pytest.mark.django_db
def test_connection_state_no_answer_without_day_uses_try_again_text(gmail_env: GmailEnv) -> None:
    _connect(gmail_env, address="")
    MailReading.objects.update(read_from=None, problem=MailReadingProblem.NO_ANSWER)
    st = services.connection_state(now=T0)
    assert st.needs_day is True
    assert st.problem == MailReadingProblem.NO_ANSWER
    assert st.page_message == "Không kết nối được với Gmail. Thử lại sau vài phút."


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("error", "expected_problem"),
    [
        (KeyRefused(), MailReadingProblem.KEY_REFUSED),
        (ClientGone(), MailReadingProblem.CLIENT_GONE),
        (ApiOff(), MailReadingProblem.API_OFF),
    ],
)
def test_preview_records_connection_errors_under_key_lock_and_saves_no_mail(
    gmail_env: GmailEnv, error: Exception, expected_problem: MailReadingProblem
) -> None:
    _connect(gmail_env, address=ADDR_A)
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.newest_error = error
    with pytest.raises(type(error)):
        services.preview(now=T0)
    row = MailReading.objects.get()
    assert row.problem == expected_problem
    assert row.failing_since == T0
    assert row.last_ok_at is None
    assert row.complete_at is None
    assert BankMail.objects.count() == 0
    assert LedgerEntry.objects.count() == 0


@pytest.mark.django_db
def test_preview_wrong_mailbox_no_answer_disconnect_and_success_clearing(
    gmail_env: GmailEnv,
) -> None:
    # 1. WrongMailbox is recorded.
    services.take_mails([_card_raw("known1", when=T0)], mailbox=services.mailbox_of(ADDR_A), now=T0)
    _connect(gmail_env, address=ADDR_B)
    with pytest.raises(services.WrongMailbox):
        services.preview(now=T0)
    assert MailReading.objects.get().problem == MailReadingProblem.WRONG_MAILBOX
    assert BankMail.objects.count() == 1

    # 2. NoAnswer is NOT recorded.
    _connect(gmail_env, address=ADDR_A)
    gmail_env.box.newest_error = NoAnswer()
    with pytest.raises(NoAnswer):
        services.preview(now=T0)
    row = MailReading.objects.get()
    assert row.problem == MailReadingProblem.NONE
    assert row.failing_since is None
    gmail_env.box.newest_error = None

    # 3. Disconnected mid-preview writes nothing (neither error nor clear).
    MailReading.objects.update(problem=MailReadingProblem.API_OFF, failing_since=T0)
    gmail_env.box.newest_error = KeyRefused()
    gmail_env.box.on_call = lambda where: services.disconnect() if where == "newest" else None
    with pytest.raises(KeyRefused):
        services.preview(now=T0)
    # disconnect() cleared problem; preview must not overwrite it with KEY_REFUSED.
    assert MailReading.objects.get().problem == MailReadingProblem.NONE
    gmail_env.box.newest_error = None
    gmail_env.box.on_call = None

    # 4. On success, clears every problem except UNEXPECTED without touching window timestamps.
    dec20 = datetime(2026, 12, 20, 3, 0, tzinfo=UTC)
    dec21 = datetime(2026, 12, 21, 3, 0, tzinfo=UTC)
    _connect(gmail_env, address=ADDR_A)
    gmail_env.box.mails = {"p1": _card_raw("p1", when=T0)}
    for problem in (
        MailReadingProblem.KEY_REFUSED,
        MailReadingProblem.CLIENT_GONE,
        MailReadingProblem.API_OFF,
        MailReadingProblem.WRONG_MAILBOX,
        MailReadingProblem.NO_ANSWER,
        MailReadingProblem.KEY_STORE,
    ):
        MailReading.objects.update(
            read_from=date(2026, 12, 1),
            last_ok_at=dec20,
            complete_at=dec21,
            failing_since=T0 - timedelta(days=1),
            problem=problem,
        )
        shown = services.preview(now=T0)
        assert len(shown.mails) == 1
        row = MailReading.objects.get()
        assert row.problem == MailReadingProblem.NONE
        assert row.failing_since is None
        assert row.read_from == date(2026, 12, 1)
        assert row.last_ok_at == dec20
        assert row.complete_at == dec21

    # 5. UNEXPECTED stays on preview success.
    MailReading.objects.update(
        failing_since=T0 - timedelta(days=1),
        problem=MailReadingProblem.UNEXPECTED,
    )
    services.preview(now=T0)
    row = MailReading.objects.get()
    assert row.problem == MailReadingProblem.UNEXPECTED
    assert row.failing_since == T0 - timedelta(days=1)

    # 6. Creates no MailReading row on success when none exists.
    MailReading.objects.all().delete()
    shown2 = services.preview(now=T0)
    assert len(shown2.mails) == 1
    assert MailReading.objects.count() == 0
    assert BankMail.objects.count() == 1
    assert LedgerEntry.objects.count() == 0


# --- Round 3 review findings ----------------------------------------------------------


@pytest.mark.django_db
def test_finish_sign_in_client_gone_marks_same_active_client_only(gmail_env: GmailEnv) -> None:
    # 1. Active connected client hits ClientGone during reconnect -> records CLIENT_GONE.
    _connect(gmail_env, address=ADDR_A)
    url_same = services.start_sign_in(session_key="s1", redirect=REDIRECT, client=None, now=T0)
    st_same = parse_qs(urlsplit(url_same).query)["state"][0]
    gmail_env.sign_in.exchange_result = ClientGone()
    with pytest.raises(ClientGone):
        services.finish_sign_in(session_key="s1", query={"state": st_same, "code": "c1"}, now=T0)
    assert MailReading.objects.get().problem == MailReadingProblem.CLIENT_GONE

    # 2. A wrong new file (CLIENT_B) hitting ClientGone never marks the active key (CLIENT_A).
    _connect(gmail_env, address=ADDR_A)
    url_new = services.start_sign_in(session_key="s2", redirect=REDIRECT, client=CLIENT_B, now=T0)
    st_new = parse_qs(urlsplit(url_new).query)["state"][0]
    gmail_env.sign_in.exchange_result = ClientGone()
    with pytest.raises(ClientGone):
        services.finish_sign_in(session_key="s2", query={"state": st_new, "code": "c2"}, now=T0)
    assert MailReading.objects.get().problem == MailReadingProblem.NONE


@pytest.mark.django_db
def test_disconnected_during_first_address_wrong_mailbox_stops_quietly(
    gmail_env: GmailEnv,
) -> None:
    services.take_mails([_card_raw("k1", when=T0)], mailbox=services.mailbox_of(ADDR_A), now=T0)
    _connect(gmail_env, address="")
    MailReading.objects.update(read_from=date(2026, 12, 1))
    gmail_env.box.email_address = ADDR_B
    gmail_env.box.on_call = lambda where: services.disconnect() if where == "address" else None

    res = services.read_new_mails(now=T0)
    assert res.stopped is True
    assert MailReading.objects.get().problem == MailReadingProblem.NONE
