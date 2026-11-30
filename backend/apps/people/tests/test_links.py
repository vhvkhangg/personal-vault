"""Reading a pasted text for the quick check (docs/modules/people.md → Slice 4)."""

from uuid import UUID

import pytest

from apps.people.links import clean_link, read

TIKTOK = UUID("01a21afd-4d77-7357-b526-cc329088ca3b")
YOUTUBE = UUID("01a21afd-4d77-7357-b526-cc3817dc6d7e")
X = UUID("01a21afd-4d77-7357-b526-cc39e29e637b")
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
        ("https://youtu.be/abc", "abc", YOUTUBE),
        ("https://www.youtube.com/@kenh", "kenh", YOUTUBE),
        ("https://ten.fanbox.cc/posts/1", "posts", FANBOX),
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
