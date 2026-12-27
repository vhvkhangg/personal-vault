"""Reading a pasted text for the quick check (docs/modules/people.md → Slice 4)."""

from uuid import UUID

import pytest

from apps.people.links import clean_link, read

TIKTOK = UUID("01a21afd-4d77-7357-b526-cc329088ca3b")
FACEBOOK = UUID("01a21afd-4d77-7357-b526-cc33e81ba685")
YOUTUBE = UUID("01a21afd-4d77-7357-b526-cc3817dc6d7e")
X = UUID("01a21afd-4d77-7357-b526-cc39e29e637b")
DOUYIN = UUID("01a21afd-4d77-7357-b526-cc311dbdfbc2")
WEIBO = UUID("01a21afd-4d77-7357-b526-cc35fce8fcc5")
PIXIV = UUID("01a21afd-4d77-7357-b526-cc3b9b7ef493")
FANBOX = UUID("01a21afd-4d77-7357-b526-cc3c605b0305")


@pytest.mark.parametrize(
    ("pasted", "cleaned"),
    [
        ("HTTPS://www.TikTok.com/@Kenh/?lang=vi#top", "tiktok.com/@kenh"),
        ("http://m.facebook.com/kenh/", "facebook.com/kenh"),
        ("https://x.com/kenh", "x.com/kenh"),
    ],
)
def test_links_are_compared_after_cleaning(pasted: str, cleaned: str) -> None:
    assert clean_link(pasted) == cleaned


@pytest.mark.parametrize(
    ("pasted", "handle", "platform"),
    [
        ("https://www.tiktok.com/@kenh_thu/video/1", "kenh_thu", TIKTOK),
        ("https://vm.tiktok.com/@kenh_thu", "kenh_thu", TIKTOK),
        ("https://x.com/kenh/status/1", "kenh", X),
        ("https://twitter.com/kenh", "kenh", X),
        ("https://youtu.be/abc", None, YOUTUBE),  # a video link names no account
        ("https://www.youtube.com/@kenh", "kenh", YOUTUBE),
        ("https://ten.fanbox.cc/posts/1", None, FANBOX),  # "posts" is not a handle
        ("https://www.douyin.com/user/MS4wLjAB", None, DOUYIN),
        ("https://weibo.com/u/123", None, WEIBO),
        ("https://weibo.com/n/ten", None, WEIBO),
        ("https://www.youtube.com/shorts/abc", None, YOUTUBE),
        ("https://vt.tiktok.com/ZSabc/", None, TIKTOK),
        ("https://www.tiktok.com/t/ZTabc/", None, TIKTOK),
        ("https://www.youtube.com/channel/UCabc", None, YOUTUBE),
        ("https://example.com/kenh", "kenh", None),
        ("https://notpixiv.net/kenh", "kenh", None),  # a host must end on a dot boundary
        ("https://example.com", None, None),
    ],
)
def test_a_link_gives_a_handle_and_maybe_a_platform(
    pasted: str, handle: str | None, platform: UUID | None
) -> None:
    reading = read(pasted)
    assert (reading.link, reading.url) == (clean_link(pasted), pasted)
    assert (reading.handle, reading.platform_id) == (handle, platform)
    assert (reading.external_id, reading.name) == (None, None)


def test_a_plain_token_may_be_a_handle_an_id_or_a_name() -> None:
    at = read("  @Kenh_Thu ")
    assert (at.link, at.handle, at.external_id, at.name) == (None, "Kenh_Thu", None, "Kenh_Thu")
    digits = read("123456")
    assert (digits.handle, digits.external_id, digits.name) == ("123456", "123456", "123456")
    token = read("UCabc_123")  # an id need not be digits
    assert (token.handle, token.external_id) == ("UCabc_123", "UCabc_123")
    words = read("Kênh Ánh Dương")
    assert (words.handle, words.external_id, words.name) == (None, None, "Kênh Ánh Dương")
    assert read("   ").name is None


def test_a_link_python_cannot_read_never_raises() -> None:
    # A full-width solidus from a share text makes urlsplit refuse the host (NFKC).
    odd = "https://weibo.com\uff0fu\uff0fkenh"
    assert clean_link(odd) == ""
    assert read(odd).link is None  # read as plain text, matching no stored link
    assert clean_link("https://[not-an-ip]/x") == ""


def test_percent_encoded_paths_compare_decoded() -> None:
    assert clean_link("https://weibo.com/n/%E5%90%8D") == clean_link("https://weibo.com/n/\u540d")


@pytest.mark.django_db
def test_the_domains_name_the_seeded_platforms() -> None:
    from apps.people.links import PLATFORM_DOMAINS
    from apps.people.models import Platform

    seeded = set(Platform.objects.filter(seeded=True).values_list("pk", flat=True))
    assert set(PLATFORM_DOMAINS) == seeded


def test_an_unreadable_link_is_no_handle_or_id() -> None:
    odd = read("https://weibo.com\uff0fu\uff0fkenh")
    assert (odd.handle, odd.external_id) == (None, None)


def test_account_query_keys_are_kept_and_other_queries_dropped() -> None:
    fb_a = clean_link("https://www.facebook.com/profile.php?id=111")
    fb_b = clean_link("https://www.facebook.com/profile.php?id=222")
    assert fb_a != fb_b
    assert fb_a == "facebook.com/profile.php?id=111"
    assert clean_link("https://www.facebook.com/profile.php?id=111&ref=x") == fb_a
    assert clean_link("https://www.facebook.com/profile.php?ref=x&ID=111") == fb_a
    assert clean_link("http://m.facebook.com/PROFILE.PHP/?ref=x&id=111#top") == fb_a
    assert (
        clean_link("https://www.pixiv.net/member.php?lang=en&ID=42") == "pixiv.net/member.php?id=42"
    )
    assert clean_link("https://tiktok.com/@a?id=5") == "tiktok.com/@a"
    assert clean_link("https://example.com/profile.php?id=111") == "example.com/profile.php"


def test_read_extracts_external_id_only_on_known_platforms() -> None:
    fb = read("https://www.facebook.com/profile.php?ref=x&id=111")
    assert (fb.platform_id, fb.handle, fb.external_id) == (FACEBOOK, None, "111")

    pixiv = read("https://www.pixiv.net/member.php?id=42")
    assert (pixiv.platform_id, pixiv.handle, pixiv.external_id) == (PIXIV, None, "42")

    weibo = read("https://weibo.com/1234567890")
    assert (weibo.platform_id, weibo.handle, weibo.external_id) == (
        WEIBO,
        "1234567890",
        "1234567890",
    )

    unknown = read("https://example.com/1234567890")
    assert (unknown.platform_id, unknown.handle, unknown.external_id) == (None, "1234567890", None)

    tiktok = read("https://tiktok.com/@a?id=5")
    assert (tiktok.platform_id, tiktok.handle, tiktok.external_id) == (TIKTOK, "a", None)


def test_watch_video_links_keep_case_sensitive_v_without_filling_handle_or_id() -> None:
    yt_a = clean_link("https://www.youtube.com/watch?v=AbC123&t=42s")
    yt_a_again = clean_link("https://m.youtube.com/watch?list=PL1&V=AbC123#frag")
    yt_lower = clean_link("https://www.youtube.com/watch?v=abc123")
    yt_b = clean_link("https://www.youtube.com/watch?v=XyZ789")
    assert yt_a == yt_a_again == "youtube.com/watch?v=AbC123"
    assert yt_a != yt_lower
    assert yt_a != yt_b
    assert yt_lower == "youtube.com/watch?v=abc123"

    fb_a = clean_link("https://www.facebook.com/watch/?v=AbC123&ref=share")
    fb_a_again = clean_link("https://m.facebook.com/watch?v=AbC123")
    fb_lower = clean_link("https://www.facebook.com/watch/?v=abc123")
    fb_b = clean_link("https://www.facebook.com/watch/?v=999")
    assert fb_a == fb_a_again == "facebook.com/watch?v=AbC123"
    assert fb_a != fb_lower
    assert fb_a != fb_b

    for pasted, platform in (
        ("https://www.youtube.com/watch?v=AbC123", YOUTUBE),
        ("https://www.facebook.com/watch/?v=123456", FACEBOOK),
    ):
        reading = read(pasted)
        assert (reading.platform_id, reading.handle, reading.external_id) == (platform, None, None)

    # Other YouTube paths (like /channel/UC...) still drop queries and match as one account.
    assert clean_link("https://www.youtube.com/channel/UCabc123?sub_confirmation=1") == clean_link(
        "https://youtube.com/channel/UCabc123"
    )
    # profile.php?id= keeps working as an account query.
    assert clean_link("https://www.facebook.com/profile.php?id=111&sk=about") == (
        "facebook.com/profile.php?id=111"
    )
