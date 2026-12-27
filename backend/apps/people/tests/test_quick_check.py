"""The quick check (docs/modules/people.md → Slice 4)."""

import json
from typing import Any

import pytest
from django.test import Client
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.fiction.tests.factories import make_fiction
from apps.people import selectors, services
from apps.people.models import Account, FollowStatus, Platform
from apps.people.selectors import check_account
from apps.people.tests.factories import PRIVATE, T0, make_account, make_person, tiktok
from apps.vault import services as vault
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import NSFW_EXACT_MESSAGE
from shared.privacy import PrivacyMode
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
def test_quick_check_drops_a_trashed_account_hidden_before_account_load() -> None:
    from collections.abc import Callable

    from django.db import connection

    account = make_account(handle="kenh_bi_an")
    vault.trash_entry(account.pk, mode=PRIVATE, now=T0)
    hid = False

    def hide_after_trash_query(
        execute: Callable[..., Any], sql: str, params: Any, many: bool, context: Any
    ) -> Any:
        nonlocal hid
        result = execute(sql, params, many, context)
        if not hid and '"deleted_at" IS NOT NULL' in sql and "pv_primary_name" in sql:
            hid = True
            Entry.objects.filter(pk=account.pk).update(nsfw=True)
        return result

    with connection.execute_wrapper(hide_after_trash_query):
        result = check_account("@kenh_bi_an", mode=PUBLIC, platform_id=None)

    assert hid
    assert result.matches == []


@pytest.mark.django_db
def test_at_most_ten_results() -> None:
    for number in range(12):
        make_account(f"Kênh {number}", handle="cung_handle", platform=tiktok())
    assert len(ids("@cung_handle")) == 10


@pytest.mark.django_db
def test_hidden_matches_answer_only_the_fixed_text_whatever_matched() -> None:
    make_account(
        "Riêng CANARY-PRIVATE", handle="bi_mat", external_id="999",
        url="https://tiktok.com/@bi_mat", nsfw=True,
    )  # fmt: skip
    answers = [
        check_account(text, mode=PUBLIC, platform_id=None)
        for text in ("@bi_mat", "999", "https://tiktok.com/@bi_mat", "Riêng CANARY-PRIVATE")
    ]
    for answer in answers:
        assert answer.matches == []
        assert (answer.nsfw_exact, answer.message) == (True, NSFW_EXACT_MESSAGE)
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


@pytest.mark.django_db
def test_a_hidden_match_beside_a_visible_one_raises_no_flag() -> None:
    shown = make_account("Công khai", handle="lan")
    make_account(
        "Riêng CANARY-PRIVATE", platform=Platform.objects.get(name="Instagram"), handle="lan",
        nsfw=True,
    )  # fmt: skip
    answer = check_account("@lan", mode=PUBLIC, platform_id=None)
    assert [m.account_id for m in answer.matches] == [shown.pk]
    assert (answer.nsfw_exact, answer.message) == (False, None)  # nothing more is told


@pytest.mark.django_db
def test_a_hidden_account_in_the_trash_answers_the_fixed_text() -> None:
    hidden = make_account("Riêng CANARY-PRIVATE", handle="da_xoa", nsfw=True)
    vault.trash_entry(hidden.pk, mode=PRIVATE, now=T0)
    answer = check_account("@da_xoa", mode=PUBLIC, platform_id=None)
    assert (answer.matches, answer.nsfw_exact) == ([], True)


@pytest.mark.django_db
def test_a_hidden_similar_name_answers_its_fixed_text_and_keeps_the_form() -> None:
    make_account("Bí mật riêng CANARY-PRIVATE", handle="bm", nsfw=True)
    answer = check_account("bí mật", mode=PUBLIC, platform_id=None)
    assert (answer.matches, answer.nsfw_exact, answer.nsfw_similar) == ([], False, True)
    assert answer.message == "Có thể trùng với một mục NSFW"
    assert answer.prefill is not None  # no exact match: adding stays one step


@pytest.mark.parametrize("source", ["person", "story", "account"])
@pytest.mark.parametrize("exact", [False, True])
@pytest.mark.django_db
def test_hidden_name_flags_only_cover_accounts_in_scope(source: str, exact: bool) -> None:
    name = "Mây xanh CANARY-PRIVATE"
    if source == "person":
        make_person(name, nsfw=True)
    elif source == "story":
        make_fiction(name, nsfw=True)
    else:
        make_account(name, nsfw=True)

    text = name if exact else "Mây xanh"
    for platform in (None, tiktok(), Platform.objects.get(name="Douyin")):
        hidden_match = source == "account" and (platform is None or platform.name == "TikTok")
        result = check_account(text, mode=PUBLIC, platform_id=platform.pk if platform else None)
        assert result.matches == []
        assert result.nsfw_exact is (hidden_match and exact)
        assert result.nsfw_similar is (hidden_match and not exact)
        assert (result.prefill is None) is (hidden_match and exact)


@pytest.mark.django_db
def test_hidden_account_name_does_not_change_visible_cross_platform_results() -> None:
    exact = make_account("Mây xanh")
    similar = make_account("Mây xanh Mới", handle="moi")
    make_account("Mây xanh CANARY-PRIVATE", handle="rieng", nsfw=True)

    platform = Platform.objects.get(name="Douyin")
    answer = check_account("Mây xanh", mode=PUBLIC, platform_id=platform.pk)
    assert [m.account_id for m in answer.matches] == [exact.pk, similar.pk]
    assert not answer.nsfw_exact
    assert not answer.nsfw_similar


@pytest.mark.django_db
def test_the_form_fills_what_was_read() -> None:
    assert check_account("  @ ", mode=PUBLIC, platform_id=None).prefill is None  # nothing read
    digits = check_account("123456", mode=PUBLIC, platform_id=None).prefill
    assert digits is not None
    assert (digits.handle, digits.external_id) == (None, "123456")  # digits: the id field


@pytest.mark.django_db
def test_the_admin_add_shows_a_clash_as_a_form_error() -> None:
    client = make_owner_client()
    unlock(client)
    make_account(external_id="555")
    page = client.post("/admin/people/account/check/", {
        "add": "1", "name": "Trùng", "platform": tiktok().pk, "handle": "", "external_id": "555",
        "url": "", "status": "", "reason": "", "seen_at": "",
    })  # fmt: skip
    assert page.status_code == 200  # a form error, not a 500
    assert list(page.context["add_form"].non_field_errors()) == [
        services.AccountExists.public_message
    ]
    assert Account.objects.count() == 1


# --- property: PUBLIC sees exactly the visible matches; the flag only for hidden alone --

pool = st.lists(st.tuples(st.sampled_from(["a", "b"]), st.booleans()), max_size=5)


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(accounts=pool)
def test_public_answer_is_the_visible_part_of_the_private_one(
    accounts: list[tuple[str, bool]],
) -> None:
    Entry.objects.all().delete()
    made = []
    for number, (handle, hidden) in enumerate(accounts):
        name = f"Kênh {number} CANARY-PRIVATE" if hidden else f"Kênh {number}"
        made.append((make_account(name, handle=handle, nsfw=hidden), handle, hidden))
    for handle in ("a", "b"):
        public = check_account(f"@{handle}", mode=PUBLIC, platform_id=None)
        private = check_account(f"@{handle}", mode=PRIVATE, platform_id=None)
        visible = {a.pk for a, h, hidden in made if h == handle and not hidden}
        any_hidden = any(h == handle and hidden for _a, h, hidden in made)
        assert {m.account_id for m in public.matches} == visible
        assert {m.account_id for m in private.matches} == {a.pk for a, h, _x in made if h == handle}
        assert public.nsfw_exact is (any_hidden and not visible)
        assert (public.prefill is None) is bool(visible or any_hidden)


@pytest.mark.django_db
def test_digits_read_from_a_link_fill_the_id_field() -> None:
    prefill = check_account("https://weibo.com/1234567890", mode=PUBLIC, platform_id=None).prefill
    assert prefill is not None
    assert (prefill.handle, prefill.external_id) == (None, "1234567890")


@pytest.mark.django_db
def test_facebook_and_pixiv_profile_ids_distinguish_accounts_and_match_stored_ids() -> None:
    facebook = Platform.objects.get(name="Facebook")
    pixiv = Platform.objects.get(name="Pixiv")
    weibo = Platform.objects.get(name="Weibo")

    fb_by_link = make_account(
        "FB 111", platform=facebook, handle="", url="https://www.facebook.com/profile.php?id=111"
    )
    fb_by_id = make_account("FB 222", platform=facebook, handle="", external_id="222")
    pixiv_same_id = make_account("Pixiv 222", platform=pixiv, handle="", external_id="222")
    weibo_by_id = make_account("Weibo ID", platform=weibo, handle="", external_id="987654")
    weibo_by_handle = make_account("Weibo Handle", platform=weibo, handle="555444")

    # ?id=111 and ?id=222 do not collide; query order/case/m.facebook.com all match.
    for url in (
        "https://www.facebook.com/profile.php?id=111&ref=x",
        "https://www.facebook.com/profile.php?ref=x&ID=111",
        "http://m.facebook.com/profile.php?id=111",
    ):
        found = check_account(url, mode=PRIVATE, platform_id=None)
        assert [(m.account_id, m.matched_by) for m in found.matches] == [(fb_by_link.pk, "link")]

    # Stored with only external_id is found from link; another platform's same id is not.
    found_fb = check_account(
        "https://www.facebook.com/profile.php?id=222", mode=PRIVATE, platform_id=None
    )
    assert [(m.account_id, m.matched_by) for m in found_fb.matches] == [(fb_by_id.pk, "id")]
    found_pixiv = check_account(
        "https://www.pixiv.net/member.php?id=222", mode=PRIVATE, platform_id=None
    )
    assert [(m.account_id, m.matched_by) for m in found_pixiv.matches] == [(pixiv_same_id.pk, "id")]

    # Digits path on known platform finds both external_id-only and digits-as-handle accounts.
    assert [
        (m.account_id, m.matched_by)
        for m in check_account("https://weibo.com/987654", mode=PRIVATE, platform_id=None).matches
    ] == [(weibo_by_id.pk, "id")]
    assert [
        (m.account_id, m.matched_by)
        for m in check_account("https://weibo.com/555444", mode=PRIVATE, platform_id=None).matches
    ] == [(weibo_by_handle.pk, "handle")]

    # Unknown site with digits in path gives no external_id and does not match an id-only account.
    unknown = check_account("https://example.com/987654", mode=PRIVATE, platform_id=None)
    assert unknown.matches == []
    assert unknown.prefill is not None
    assert (unknown.prefill.handle, unknown.prefill.external_id) == ("987654", None)

    # New Facebook profile link prefills external_id (and no handle).
    unmatched = check_account(
        "https://www.facebook.com/profile.php?id=333&ref=x", mode=PUBLIC, platform_id=None
    )
    assert unmatched.matches == []
    assert unmatched.prefill == selectors.Prefill(
        platform_id=facebook.pk,
        handle=None,
        external_id="333",
        url="https://www.facebook.com/profile.php?id=333&ref=x",
        name=None,
    )

    # tiktok.com/@a?id=5 ignores the query.
    tk = check_account("https://tiktok.com/@a?id=5", mode=PUBLIC, platform_id=None)
    assert tk.prefill is not None
    assert (tk.prefill.handle, tk.prefill.external_id) == ("a", None)


@pytest.mark.django_db
def test_hidden_profile_id_match_answers_only_the_fixed_text() -> None:
    facebook = Platform.objects.get(name="Facebook")
    make_account(
        "FB CANARY-PRIVATE",
        platform=facebook,
        handle="",
        external_id="777",
        nsfw=True,
    )
    hit = check_account(
        "https://www.facebook.com/profile.php?id=777&ref=share", mode=PUBLIC, platform_id=None
    )
    assert (hit.matches, hit.nsfw_exact, hit.message, hit.prefill) == (
        [],
        True,
        NSFW_EXACT_MESSAGE,
        None,
    )
    other = check_account(
        "https://www.facebook.com/profile.php?id=888", mode=PUBLIC, platform_id=None
    )
    assert (other.matches, other.nsfw_exact, other.message) == ([], False, None)
    assert other.prefill is not None
    assert other.prefill.external_id == "888"


@pytest.mark.django_db
@pytest.mark.parametrize(
    ("identity", "decision", "error"),
    [
        ({}, {}, services.InvalidAccountValue),
        # NFC expands this combining mark to two characters, past the service's limit.
        ({"handle": "kenhthu"}, {"status": "considering", "reason": "\u0344" * 251},
         services.InvalidDecision),
    ],
)  # fmt: skip
def test_quick_add_shows_the_specific_validation_message(
    identity: dict[str, str],
    decision: dict[str, str],
    error: type[services.InvalidAccountValue | services.InvalidDecision],
) -> None:
    client = make_owner_client()
    unlock(client)
    page = client.post("/admin/people/account/check/", {
        "add": "1", "name": "Kênh thử", "platform": tiktok().pk, **identity, **decision,
    })  # fmt: skip
    assert page.status_code == 200
    assert list(page.context["add_form"].non_field_errors()) == [error.public_message]


@pytest.mark.django_db
def test_video_links_are_distinct_and_channel_links_ignore_queries() -> None:
    youtube = Platform.objects.get(name="YouTube")
    facebook = Platform.objects.get(name="Facebook")
    yt_video = make_account(
        "Video YT", platform=youtube, handle="", url="https://www.youtube.com/watch?v=AbC123"
    )
    fb_video = make_account(
        "Video FB", platform=facebook, handle="", url="https://www.facebook.com/watch/?v=AbC999"
    )
    yt_channel = make_account(
        "Kênh YT", platform=youtube, handle="", url="https://www.youtube.com/channel/UCabc123"
    )

    # Same video twice matches; another video or case misses and fills neither handle nor id.
    hit_yt = check_account(
        "https://m.youtube.com/watch?v=AbC123&t=12s", mode=PUBLIC, platform_id=None
    )
    assert [(m.account_id, m.matched_by) for m in hit_yt.matches] == [
        (yt_video.pk, selectors.MatchedBy.LINK)
    ]

    for other_url, expected_platform in (
        ("https://www.youtube.com/watch?v=abc123", youtube.pk),
        ("https://www.youtube.com/watch?v=XyZ789", youtube.pk),
        ("https://www.facebook.com/watch/?v=abc999", facebook.pk),
        ("https://www.facebook.com/watch/?v=111222", facebook.pk),
    ):
        missed = check_account(other_url, mode=PUBLIC, platform_id=None)
        assert missed.matches == []
        assert missed.prefill is not None
        assert (
            missed.prefill.platform_id,
            missed.prefill.handle,
            missed.prefill.external_id,
        ) == (expected_platform, None, None)

    hit_fb = check_account(
        "https://m.facebook.com/watch?v=AbC999&ref=share", mode=PUBLIC, platform_id=None
    )
    assert [(m.account_id, m.matched_by) for m in hit_fb.matches] == [
        (fb_video.pk, selectors.MatchedBy.LINK)
    ]

    hit_channel = check_account(
        "https://www.youtube.com/channel/UCabc123?sub_confirmation=1",
        mode=PUBLIC,
        platform_id=None,
    )
    assert [(m.account_id, m.matched_by) for m in hit_channel.matches] == [
        (yt_channel.pk, selectors.MatchedBy.LINK)
    ]


@pytest.mark.django_db
def test_handle_and_id_matching_uses_unicode_nfc_casefold_and_hides_nsfw() -> None:
    # Handles: Vietnamese and sharp-s in both directions, plus NFD input.
    lower_handle = make_account("Kênh một", handle="đào")
    upper_handle = make_account("Kênh hai", handle="Đức")
    sharp_handle = make_account("Kênh ba", handle="Straße")
    upper_ss_handle = make_account("Kênh bốn", handle="MASSE")

    for query, expected_id in (
        ("@Đào", lower_handle.pk),
        ("@Đa\u0300o", lower_handle.pk),
        ("@đức", upper_handle.pk),
        ("@STRASSE", sharp_handle.pk),
        ("@Maße", upper_ss_handle.pk),
    ):
        result = check_account(query, mode=PUBLIC, platform_id=None)
        assert [(m.account_id, m.matched_by) for m in result.matches] == [
            (expected_id, selectors.MatchedBy.HANDLE)
        ], query

    # External IDs: Vietnamese and sharp-s in both directions.
    lower_id = make_account("ID một", handle="", external_id="đào-1")
    upper_id = make_account("ID hai", handle="", external_id="Đức-2")
    sharp_id = make_account("ID ba", handle="", external_id="Straße-3")
    upper_ss_id = make_account("ID bốn", handle="", external_id="MASSE-4")

    for query, expected_id in (
        ("Đào-1", lower_id.pk),
        ("đức-2", upper_id.pk),
        ("STRASSE-3", sharp_id.pk),
        ("Maße-4", upper_ss_id.pk),
    ):
        result = check_account(query, mode=PUBLIC, platform_id=None)
        assert [(m.account_id, m.matched_by) for m in result.matches] == [
            (expected_id, selectors.MatchedBy.ID)
        ], query

    # Hidden (NSFW) account matched by non-ASCII casefold handle or id gives only the fixed text.
    make_account("Ẩn CANARY-PRIVATE", handle="hồng", external_id="Đỏ-9", nsfw=True)
    make_account("Ẩn Đức CANARY-PRIVATE", handle="große", external_id="STRASSE-9", nsfw=True)
    for query in ("@Hồng", "đỏ-9", "@GROSSE", "Straße-9"):
        hidden = check_account(query, mode=PUBLIC, platform_id=None)
        assert (hidden.matches, hidden.nsfw_exact, hidden.message, hidden.prefill) == (
            [],
            True,
            NSFW_EXACT_MESSAGE,
            None,
        ), query


@pytest.mark.django_db
def test_hidden_link_flag_respects_chosen_platform_while_visible_links_always_match() -> None:
    youtube = Platform.objects.get(name="YouTube")
    facebook = Platform.objects.get(name="Facebook")
    video_url = "https://www.youtube.com/watch?v=HidDen123"
    client = make_owner_client()

    # Baseline before the hidden account exists (Facebook chosen).
    baseline_selector = check_account(video_url, mode=PUBLIC, platform_id=facebook.pk)
    baseline_api = send(client, {"text": video_url, "platform": str(facebook.pk)}).json()

    hidden = make_account(
        "Video ẩn CANARY-PRIVATE", platform=youtube, handle="", url=video_url, nsfw=True
    )

    # Selector (PUBLIC): no platform or YouTube -> flag; Facebook -> identical to missing.
    for chosen in (None, youtube.pk):
        flagged = check_account(video_url, mode=PUBLIC, platform_id=chosen)
        assert (flagged.matches, flagged.nsfw_exact, flagged.message, flagged.prefill) == (
            [],
            True,
            NSFW_EXACT_MESSAGE,
            None,
        )
    other_platform = check_account(video_url, mode=PUBLIC, platform_id=facebook.pk)
    assert other_platform == baseline_selector
    assert (other_platform.nsfw_exact, other_platform.message) == (False, None)

    # API without PIN, and normal API with PIN: same PUBLIC rules; NSFW section lists it.
    def post_section(body: dict[str, Any]) -> Any:
        return client.post(
            "/api/nsfw/accounts/check", data=json.dumps(body), content_type="application/json"
        )

    for pin_open in (False, True):
        if pin_open:
            unlock(client)
        for body in ({"text": video_url}, {"text": video_url, "platform": str(youtube.pk)}):
            flagged_api = send(client, body).json()
            assert (
                flagged_api["matches"],
                flagged_api["nsfw_exact"],
                flagged_api["message"],
                flagged_api["prefill"],
            ) == ([], True, NSFW_EXACT_MESSAGE, None)
        other_api = send(client, {"text": video_url, "platform": str(facebook.pk)}).json()
        assert other_api == baseline_api
        if pin_open:
            shown = post_section({"text": video_url, "platform": str(facebook.pk)}).json()
            assert [(m["id"], m["matched_by"]) for m in shown["matches"]] == [
                (str(hidden.pk), "link")
            ]
            assert (shown["nsfw_exact"], shown["prefill"]) == (False, None)

    # A visible account with the same link still matches even when Facebook is chosen.
    visible = make_account("Video công khai", platform=youtube, handle="", url=video_url)
    for mode in (PUBLIC, PRIVATE):
        found = check_account(video_url, mode=mode, platform_id=facebook.pk)
        expected_ids = [visible.pk] if mode is PUBLIC else [visible.pk, hidden.pk]
        assert {m.account_id for m in found.matches} == set(expected_ids)
        assert all(m.matched_by is selectors.MatchedBy.LINK for m in found.matches)
        assert (found.nsfw_exact, found.prefill) == (False, None)

    client.post("/privacy/lock/")
    for pin_open in (False, True):
        if pin_open:
            unlock(client)
        public_visible = send(client, {"text": video_url, "platform": str(facebook.pk)}).json()
        assert [(m["id"], m["matched_by"]) for m in public_visible["matches"]] == [
            (str(visible.pk), "link")
        ]
        assert (public_visible["nsfw_exact"], public_visible["prefill"]) == (False, None)
    private_visible = post_section({"text": video_url, "platform": str(facebook.pk)}).json()
    assert {m["id"] for m in private_visible["matches"]} == {str(visible.pk), str(hidden.pk)}
    assert (private_visible["nsfw_exact"], private_visible["prefill"]) == (False, None)
