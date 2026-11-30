"""The quick check (docs/modules/people.md → Slice 4)."""

import json
from typing import Any

import pytest
from django.test import Client

from apps.people import selectors, services
from apps.people.models import Account, FollowStatus, Platform
from apps.people.selectors import check_account
from apps.people.tests.factories import PRIVATE, T0, make_account, tiktok
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from apps.vault.selectors import PRIVATE_EXACT_MESSAGE
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

PUBLIC = PrivacyMode.PUBLIC


def ids(text: str, *, mode: PrivacyMode = PRIVATE, platform: Platform | None = None) -> list[Any]:
    result = check_account(text, mode=mode, platform_id=platform.pk if platform else None)
    return [m.account_id for m in result.matches]


@pytest.mark.django_db
def test_a_link_matches_the_stored_link_after_cleaning() -> None:
    account = make_account(url="https://www.tiktok.com/@kenh_thu")
    result = check_account("http://m.tiktok.com/@Kenh_Thu/?a=1", mode=PRIVATE, platform_id=None)
    assert [(m.account_id, m.matched_by) for m in result.matches] == [(account.pk, "link")]


@pytest.mark.django_db
def test_a_link_gives_a_handle_on_its_platform() -> None:
    on_tiktok = make_account(handle="kenh_thu")
    make_account("Douyin", platform=Platform.objects.get(name="Douyin"), handle="kenh_thu")
    result = check_account("https://tiktok.com/@kenh_thu/video/9", mode=PRIVATE, platform_id=None)
    assert [(m.account_id, m.matched_by) for m in result.matches] == [(on_tiktok.pk, "handle")]


@pytest.mark.django_db
def test_handles_and_ids_match_exactly_on_the_chosen_platform() -> None:
    douyin = Platform.objects.get(name="Douyin")
    first = make_account(handle="Kenh")
    second = make_account("Kênh Douyin", platform=douyin, handle="kenh", external_id="777")
    assert set(ids("@KENH")) == {first.pk, second.pk}  # no platform: every platform
    assert ids("@kenh", platform=douyin) == [second.pk]
    assert ids("777") == [second.pk]
    assert ids("@ken") == []  # exact only


@pytest.mark.django_db
def test_names_match_exactly_or_closely_exact_first() -> None:
    close = make_account("Kênh Ánh Dương Mới", handle="moi")
    exact = make_account("Ánh Dương", handle="anh_duong")
    result = check_account("ánh dương", mode=PRIVATE, platform_id=None)
    assert [(m.account_id, m.matched_by) for m in result.matches] == [
        (exact.pk, "name"),
        (close.pk, "similar name"),
    ]


@pytest.mark.django_db
def test_a_match_carries_its_decision_badge_and_trash_mark() -> None:
    account = make_account(handle="kenh")
    services.add_decision(account.pk, mode=PRIVATE, now=T0, status=FollowStatus.NOT_FOLLOWING)
    [match] = check_account("@kenh", mode=PRIVATE, platform_id=None).matches
    assert (match.status, match.platform, match.in_trash) == (
        FollowStatus.NOT_FOLLOWING, "TikTok", False,
    )  # fmt: skip
    vault.trash_entry(account.pk, mode=PRIVATE, now=T0)
    [trashed] = check_account("@kenh", mode=PRIVATE, platform_id=None).matches
    assert (trashed.account_id, trashed.in_trash) == (account.pk, True)


@pytest.mark.django_db
def test_at_most_ten_results() -> None:
    for number in range(12):
        make_account(f"Kênh {number}", handle="cung_handle", platform=tiktok())
    assert len(ids("@cung_handle")) == 10


@pytest.mark.django_db
def test_hidden_matches_answer_only_the_fixed_text_whatever_matched() -> None:
    make_account(
        "Riêng CANARY-PRIVATE", handle="bi_mat", external_id="999",
        url="https://tiktok.com/@bi_mat", override=Sensitivity.PRIVATE,
    )  # fmt: skip
    answers = [
        check_account(text, mode=PUBLIC, platform_id=None)
        for text in ("@bi_mat", "999", "https://tiktok.com/@bi_mat", "Riêng CANARY-PRIVATE")
    ]
    for answer in answers:
        assert answer.matches == []
        assert (answer.private_exact, answer.message) == (True, PRIVATE_EXACT_MESSAGE)
        # No "Thêm": the fixed text already says an exact match exists.
        assert answer.prefill is None
    assert len(check_account("@bi_mat", mode=PRIVATE, platform_id=None).matches) == 1


@pytest.mark.django_db
def test_prefill_only_without_an_exact_visible_match() -> None:
    nothing = check_account("https://www.tiktok.com/@kenh_moi", mode=PUBLIC, platform_id=None)
    assert nothing.prefill == selectors.Prefill(
        platform_id=tiktok().pk, handle="kenh_moi", external_id=None,
        url="https://www.tiktok.com/@kenh_moi", name="kenh_moi",
    )  # fmt: skip
    make_account(handle="kenh_moi")
    assert check_account("@kenh_moi", mode=PUBLIC, platform_id=None).prefill is None


# --- HTTP and admin ------------------------------------------------------------------------


def send(client: Client, body: dict[str, Any]) -> Any:
    return client.post(
        "/api/accounts/check", data=json.dumps(body), content_type="application/json"
    )


@pytest.mark.django_db
def test_the_check_over_http() -> None:
    client = make_owner_client()
    account = make_account("Kênh thử", handle="kenh")
    services.add_decision(account.pk, mode=PRIVATE, now=T0, status=FollowStatus.FOLLOWED)
    found = send(client, {"text": "@kenh"}).json()
    assert [m["id"] for m in found["matches"]] == [str(account.pk)]
    assert found["matches"][0]["status"] == "followed"
    assert found["prefill"] is None
    missing = send(client, {"text": "@khac", "platform": str(tiktok().pk)}).json()
    assert missing["matches"] == []
    assert missing["prefill"]["handle"] == "khac"
    assert send(client, {"text": "x" * 501}).status_code in (400, 422)


@pytest.mark.django_db
def test_the_admin_page_checks_and_adds_with_a_decision() -> None:
    client = make_owner_client()
    unlock(client)
    page = client.get("/admin/people/account/check/")
    assert page.status_code == 200
    assert 'autocomplete="off"' in page.content.decode()
    account = make_account("Kênh có sẵn", handle="co_san")
    services.add_decision(account.pk, mode=PRIVATE, now=T0, status=FollowStatus.CONSIDERING)
    shown = client.post("/admin/people/account/check/", {"text": "@co_san"}).content.decode()
    assert "Kênh có sẵn" in shown
    assert "Đang cân nhắc" in shown
    added = client.post("/admin/people/account/check/", {
        "add": "1", "name": "Kênh mới", "platform": tiktok().pk, "handle": "kenh_moi",
        "external_id": "", "url": "", "status": FollowStatus.FOLLOWED, "reason": "Thích",
        "seen_at": "",
    })  # fmt: skip
    assert added.status_code == 302
    new = Account.objects.get(handle="kenh_moi")
    assert getattr(selectors.get_account(new.pk, mode=PRIVATE), selectors.ACCOUNT_STATUS) == (
        FollowStatus.FOLLOWED
    )
    assert new.names.get().text == "Kênh mới"
    assert new.names.get().language == NameLanguage.VI
