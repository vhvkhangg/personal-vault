"""The follow decision log (docs/modules/people.md → Slice 3)."""

import json
import unicodedata
from datetime import UTC, date, datetime
from typing import Any

import pytest
from django.test import Client
from django.utils import timezone
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.people import selectors, services
from apps.people.exports import ACCOUNT_COLUMNS, account_rows
from apps.people.models import Account, FollowDecision, FollowStatus
from apps.people.services import AccountIdentity, DecisionData, InvalidDecision
from apps.people.tests.factories import PRIVATE, T0, make_account, tiktok
from apps.vault import services as vault
from apps.vault.admin_kit import STALE_DELETE_MESSAGE
from apps.vault.models import Entry, NameLanguage, SyncChange
from apps.vault.selectors import EntryNotFound, NotFoundError, visible
from apps.vault.services import NewName
from shared.ids import new_id
from shared.privacy import PrivacyMode
from tests.helpers import change_token, delete_token, form_token, make_owner_client, unlock

PUBLIC = PrivacyMode.PUBLIC
# 2026-06-01 20:00 UTC is already 2026-06-02 in Vietnam: "today" is the owner's day.
EVENING = datetime(2026, 6, 1, 20, 0, tzinfo=UTC)
NOT_FOUND = {"detail": NotFoundError.public_message}


def decide(account: Account, status: FollowStatus, **fields: Any) -> FollowDecision:
    return services.add_decision(account.pk, mode=PRIVATE, now=EVENING, status=status, **fields)


def current(account: Account, mode: PrivacyMode = PRIVATE) -> tuple[object, object]:
    row = selectors.get_account(account.pk, mode=mode)
    return getattr(row, selectors.ACCOUNT_STATUS), getattr(row, selectors.ACCOUNT_DECIDED_ON)


@pytest.mark.django_db
def test_a_decision_keeps_its_fields_and_dates_today_in_vietnam() -> None:
    account = make_account()
    rev = account.rev
    decision = decide(
        account, FollowStatus.CONSIDERING,
        reason=unicodedata.normalize("NFD", "  Hay đăng nhảy "), seen_at=" https://x.com/p/1 ",
    )  # fmt: skip
    assert (decision.status, decision.decided_on) == (FollowStatus.CONSIDERING, date(2026, 6, 2))
    assert decision.reason == unicodedata.normalize("NFC", "Hay đăng nhảy")
    assert decision.seen_at == "https://x.com/p/1"
    account.refresh_from_db()
    assert account.rev != rev  # stamped: sync sees the account's history changed


@pytest.mark.parametrize(
    "fields",
    [
        {"status": "blocked"},
        {"status": FollowStatus.FOLLOWED, "decided_on": date(2026, 6, 3)},  # after today
        {"status": FollowStatus.FOLLOWED, "decided_on": datetime(2026, 6, 1, tzinfo=UTC)},
        {"status": FollowStatus.FOLLOWED, "reason": "x" * 501},
        {"status": FollowStatus.FOLLOWED, "seen_at": "x" * 501},
    ],
)
@pytest.mark.django_db
def test_bad_decisions_are_refused(fields: dict[str, Any]) -> None:
    account = make_account()
    with pytest.raises(InvalidDecision):
        services.add_decision(account.pk, mode=PRIVATE, now=EVENING, **fields)
    assert not FollowDecision.objects.exists()


@pytest.mark.django_db
def test_the_current_decision_is_the_newest() -> None:
    account = make_account()
    assert current(account) == (None, None)
    decide(account, FollowStatus.FOLLOWED, decided_on=date(2026, 5, 1))
    decide(account, FollowStatus.UNFOLLOWED, decided_on=date(2026, 3, 1))  # older, any order
    assert current(account) == (FollowStatus.FOLLOWED, date(2026, 5, 1))
    later = decide(account, FollowStatus.CONSIDERING, decided_on=date(2026, 5, 1))
    assert current(account) == (FollowStatus.CONSIDERING, date(2026, 5, 1))  # same day: latest
    services.remove_decision(later.pk, mode=PRIVATE, now=EVENING)
    assert current(account) == (FollowStatus.FOLLOWED, date(2026, 5, 1))
    history = [d.status for d in selectors.list_decisions(account.pk, mode=PRIVATE)]
    assert history == [FollowStatus.FOLLOWED, FollowStatus.UNFOLLOWED]


@pytest.mark.django_db
def test_update_fixes_a_decision() -> None:
    account = make_account()
    decision = decide(account, FollowStatus.FOLLOWED)
    fixed = services.update_decision(
        decision.pk, mode=PRIVATE, now=EVENING,
        changes={"status": FollowStatus.NOT_FOLLOWING, "reason": "Nhầm"},
    )  # fmt: skip
    assert (fixed.status, fixed.reason) == (FollowStatus.NOT_FOLLOWING, "Nhầm")
    with pytest.raises(InvalidDecision):
        services.update_decision(decision.pk, mode=PRIVATE, now=EVENING, changes={"account": 1})


@pytest.mark.django_db
def test_an_account_can_be_saved_with_its_first_decision() -> None:
    account = services.create_account(
        mode=PUBLIC, now=EVENING, names=[NewName("Kênh mới", NameLanguage.VI)],
        platform_id=tiktok().pk, identity=AccountIdentity(handle="kenh_moi"),
        decision=DecisionData(status=FollowStatus.NOT_FOLLOWING, reason="Không hợp"),
    )  # fmt: skip
    assert current(account, PUBLIC) == (FollowStatus.NOT_FOLLOWING, date(2026, 6, 2))
    with pytest.raises(InvalidDecision):  # a bad first decision saves nothing
        services.create_account(
            mode=PRIVATE, now=EVENING, names=[NewName("Kênh khác", NameLanguage.VI)],
            platform_id=tiktok().pk, identity=AccountIdentity(handle="kenh_khac"),
            decision=DecisionData(status="blocked"),  # type: ignore[arg-type]
        )  # fmt: skip
    assert Account.objects.count() == 1


@pytest.mark.django_db
def test_the_list_filters_by_the_current_decision() -> None:
    followed, dropped, undecided = (make_account(f"Kênh {n}", handle=f"k{n}") for n in range(3))
    decide(followed, FollowStatus.FOLLOWED)
    decide(dropped, FollowStatus.FOLLOWED, decided_on=date(2026, 1, 1))
    decide(dropped, FollowStatus.UNFOLLOWED)
    by_status = {
        status: [a.pk for a in selectors.list_accounts(mode=PRIVATE, status=status)]
        for status in (FollowStatus.FOLLOWED, FollowStatus.UNFOLLOWED)
    }
    assert by_status == {
        FollowStatus.FOLLOWED: [followed.pk],
        FollowStatus.UNFOLLOWED: [dropped.pk],
    }
    assert undecided.pk in {a.pk for a in selectors.list_accounts(mode=PRIVATE)}


@pytest.mark.django_db
def test_decisions_of_hidden_and_trashed_accounts_look_missing() -> None:
    hidden = make_account("Riêng CANARY-PRIVATE", handle="rieng", nsfw=True)
    secret = decide(hidden, FollowStatus.FOLLOWED, reason="Lý do CANARY-PRIVATE")
    for account_id in (hidden.pk, new_id()):
        with pytest.raises(EntryNotFound):
            selectors.list_decisions(account_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            services.add_decision(
                account_id, mode=PUBLIC, now=EVENING, status=FollowStatus.FOLLOWED
            )
    for decision_id in (secret.pk, new_id()):
        with pytest.raises(NotFoundError):
            services.update_decision(decision_id, mode=PUBLIC, now=EVENING, changes={"reason": "x"})
        with pytest.raises(NotFoundError):
            services.remove_decision(decision_id, mode=PUBLIC, now=EVENING)
    assert list(selectors.list_accounts(mode=PUBLIC, status=FollowStatus.FOLLOWED)) == []
    gone = make_account("Đã xóa", handle="da_xoa")
    old = decide(gone, FollowStatus.FOLLOWED)
    vault.trash_entry(gone.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE):
        with pytest.raises(EntryNotFound):
            selectors.list_decisions(gone.pk, mode=mode)
        with pytest.raises(NotFoundError):
            services.remove_decision(old.pk, mode=mode, now=EVENING)


@pytest.mark.django_db
def test_the_export_shows_the_current_decision() -> None:
    account = make_account("Kênh thử", handle="kenh")
    decide(account, FollowStatus.CONSIDERING, decided_on=date(2026, 5, 1), reason="Xem thêm")
    [row] = account_rows(mode=PUBLIC)
    cells = dict(zip(ACCOUNT_COLUMNS, row.cells, strict=True))
    assert (cells["Quyết định"], cells["Ngày"], cells["Lý do"]) == (
        "Đang cân nhắc", "1/5/2026", "Xem thêm",
    )  # fmt: skip


# --- HTTP and admin ----------------------------------------------------------------------


def send(client: Client, method: str, path: str, body: dict[str, Any]) -> Any:
    return getattr(client, method)(path, data=json.dumps(body), content_type="application/json")


@pytest.mark.django_db
def test_decisions_over_http() -> None:
    client = make_owner_client()
    created = send(client, "post", "/api/accounts", {
        "names": [{"text": "Kênh", "language": "vi"}], "platform": str(tiktok().pk),
        "handle": "kenh", "decision": {"status": "considering", "seen_at": "nhóm Facebook"},
    })  # fmt: skip
    assert created.status_code == 201
    account_id = created.json()["id"]
    assert created.json()["decision"]["status"] == "considering"
    base = f"/api/accounts/{account_id}/decisions"
    added = send(client, "post", base, {"status": "followed", "reason": "Thích"})
    assert (added.status_code, added.json()["status"]) == (201, "followed")
    assert [d["status"] for d in client.get(base).json()] == ["followed", "considering"]
    path = f"/api/decisions/{added.json()['id']}"
    assert send(client, "patch", path, {"reason": "Rất thích"}).json()["reason"] == "Rất thích"
    assert client.delete(path).status_code == 204
    listed = client.get("/api/accounts?status=considering").json()["items"]
    assert [a["id"] for a in listed] == [account_id]
    later = send(client, "post", base, {"status": "followed", "decided_on": "2999-01-01"})
    assert later.status_code == 400


@pytest.mark.django_db
def test_hidden_decisions_answer_like_missing_ones() -> None:
    client = make_owner_client()
    hidden = make_account("Riêng CANARY-PRIVATE", handle="rieng", nsfw=True)
    secret = decide(hidden, FollowStatus.FOLLOWED, reason="CANARY-PRIVATE")
    assert client.get(f"/api/accounts/{hidden.pk}/decisions").json() == NOT_FOUND
    added = send(client, "post", f"/api/accounts/{hidden.pk}/decisions", {"status": "followed"})
    assert added.json() == NOT_FOUND
    assert send(client, "patch", f"/api/decisions/{secret.pk}", {"reason": "x"}).json() == NOT_FOUND
    assert client.delete(f"/api/decisions/{secret.pk}").status_code == 404


@pytest.mark.django_db
def test_admin_records_a_decision_from_the_account_page() -> None:
    client = make_owner_client()
    unlock(client)
    account = make_account("Kênh admin", handle="kenh_admin")
    decide(account, FollowStatus.CONSIDERING, reason="Đang xem")
    url = f"/admin/people/account/{account.pk}/change/"
    response = client.get(url)
    assert "Đang cân nhắc" in response.content.decode()  # the history, read-only
    saved = client.post(url, {
        **form_token(response),
        "platform": tiktok().pk, "handle": "kenh_admin", "external_id": "", "url": "",
        "holder": "", "note": "", "new_status": FollowStatus.FOLLOWED, "new_reason": "Thích",
        "new_seen_at": "", "new_decided_on": "",
    })  # fmt: skip
    assert saved.status_code == 302
    assert current(account) == (FollowStatus.FOLLOWED, timezone.localdate())  # Vietnam day
    decision = FollowDecision.objects.get(status=FollowStatus.FOLLOWED)
    delete_url = f"/admin/people/followdecision/{decision.pk}/delete/"
    client.post(delete_url, {**delete_token(client, delete_url), "post": "yes"})
    assert current(account)[0] == FollowStatus.CONSIDERING  # removed through the service


@pytest.mark.django_db
def test_decision_delete_confirmation_shows_escaped_line_and_refuses_stale_or_missing_token() -> (
    None
):
    client = make_owner_client()
    unlock(client)
    account = make_account("<b>Kênh A</b>", handle="kenh_stale")
    decision = decide(
        account,
        FollowStatus.FOLLOWED,
        decided_on=date(2026, 5, 1),
        reason="<script>lý do</script>",
        seen_at="TikTok",
    )
    bare = decide(account, FollowStatus.CONSIDERING, decided_on=date(2026, 5, 2))
    delete_url = f"/admin/people/followdecision/{decision.pk}/delete/"
    change_url = f"/admin/people/followdecision/{decision.pk}/change/"

    page = client.get(delete_url)
    assert page.status_code == 200
    html = page.content.decode()
    assert "Xóa hẳn quyết định follow này? Mục này không vào Thùng rác." in html
    assert "<b>Kênh A</b>" not in html
    assert "<script>lý do</script>" not in html
    assert (
        "&lt;b&gt;Kênh A&lt;/b&gt; · Đã follow · 01/05/2026 · &lt;script&gt;lý do&lt;/script&gt; "
        "· TikTok" in html
    )
    old_token = delete_token(client, delete_url)

    # Empty optional fields are omitted from the confirmation line.
    bare_html = client.get(f"/admin/people/followdecision/{bare.pk}/delete/").content.decode()
    assert "&lt;b&gt;Kênh A&lt;/b&gt; · Đang cân nhắc · 02/05/2026</li>" in bare_html

    # POST without token deletes nothing and redirects to the decision's change page.
    before = SyncChange.objects.count()
    missing_tok = client.post(delete_url, {"post": "yes"})
    assert missing_tok.status_code == 302
    assert missing_tok["Location"] == change_url
    assert FollowDecision.objects.filter(pk=decision.pk).exists()
    assert SyncChange.objects.count() == before
    assert STALE_DELETE_MESSAGE in client.get(change_url).content.decode()

    # Changed after delete page opened (as sync would) -> refused, newest version shown.
    services.update_decision(
        decision.pk, mode=PRIVATE, now=EVENING, changes={"reason": "Lý do mới từ đồng bộ"}
    )
    before_stale = SyncChange.objects.count()
    stale = client.post(delete_url, {**old_token, "post": "yes"})
    assert stale.status_code == 302
    assert stale["Location"] == change_url
    assert FollowDecision.objects.filter(pk=decision.pk).exists()
    assert SyncChange.objects.count() == before_stale
    reopened = client.get(change_url).content.decode()
    assert STALE_DELETE_MESSAGE in reopened
    assert "Lý do mới từ đồng bộ" in reopened

    # Fresh confirmation page deletes through the service.
    fresh = client.post(delete_url, {**delete_token(client, delete_url), "post": "yes"})
    assert fresh.status_code == 302
    assert not FollowDecision.objects.filter(pk=decision.pk).exists()


@pytest.mark.django_db
def test_list_decision_rows_loads_account_in_one_query(django_assert_num_queries: Any) -> None:
    account = make_account("Kênh một truy vấn", handle="kenh_1q")
    decide(account, FollowStatus.FOLLOWED, reason="Hay")
    with django_assert_num_queries(1):
        [row] = list(selectors.list_decision_rows(mode=PRIVATE))
        assert row.account.pk == account.pk


@pytest.mark.django_db
def test_without_pin_posting_delete_for_nsfw_decision_answers_like_missing() -> None:
    account = make_account("Kênh CANARY-PRIVATE", handle="kenh_private_del", nsfw=True)
    decision = decide(account, FollowStatus.FOLLOWED, reason="Lý do CANARY-PRIVATE")
    client = make_owner_client()  # without PIN
    unknown = new_id()

    expected = client.post(f"/admin/people/followdecision/{unknown}/delete/", {"post": "yes"})
    client.get("/admin/")
    actual = client.post(f"/admin/people/followdecision/{decision.pk}/delete/", {"post": "yes"})
    client.get("/admin/")

    assert actual.status_code == expected.status_code
    assert actual.headers.get("Location") == expected.headers.get("Location")
    assert FollowDecision.objects.filter(pk=decision.pk).exists()


# --- property: a decision shows exactly when its account does ----------------------------

specs = st.lists(
    st.tuples(
        st.booleans(),  # nsfw
        st.booleans(),  # trashed
    ),
    max_size=5,
)


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=specs)
def test_a_decision_shows_exactly_when_its_account_does(
    specs: list[tuple[bool, bool]],
) -> None:
    Entry.objects.all().delete()
    made = []
    for number, (nsfw, trashed) in enumerate(specs):
        account = make_account(f"Kênh {number} CANARY-PRIVATE", handle=f"k{number}", nsfw=nsfw)
        decision = decide(account, FollowStatus.FOLLOWED)
        if trashed:
            vault.trash_entry(account.pk, mode=PRIVATE, now=T0)
        made.append((account, decision))
    for mode in (PUBLIC, PRIVATE):
        seen = set(visible(Entry.objects.all(), mode=mode).values_list("pk", flat=True))
        followed = {a.pk for a in selectors.list_accounts(mode=mode, status=FollowStatus.FOLLOWED)}
        for account, decision in made:
            shown = account.pk in seen
            assert (account.pk in followed) is shown
            if shown:
                assert len(selectors.list_decisions(account.pk, mode=mode)) == 1
                assert selectors.get_decision(decision.pk, mode=mode).pk == decision.pk
            else:
                with pytest.raises(EntryNotFound):
                    selectors.list_decisions(account.pk, mode=mode)
                with pytest.raises(NotFoundError):
                    selectors.get_decision(decision.pk, mode=mode)


@pytest.mark.django_db
def test_the_decision_page_shows_a_later_date_as_a_form_error() -> None:
    client = make_owner_client()
    unlock(client)
    decision = decide(make_account(), FollowStatus.FOLLOWED, decided_on=date(2026, 5, 1))
    url = f"/admin/people/followdecision/{decision.pk}/change/"
    page = client.post(url, {
        **change_token(client, url),
        "status": FollowStatus.FOLLOWED, "decided_on": "2999-01-01", "reason": "", "seen_at": "",
    })  # fmt: skip
    assert page.status_code == 200  # a form error, not a 500
    assert "không được sau hôm nay" in page.content.decode()  # the date rule, not another
    decision.refresh_from_db()
    assert decision.decided_on == date(2026, 5, 1)
