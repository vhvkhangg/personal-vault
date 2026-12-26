from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from unicodedata import normalize

import pytest
from hypothesis import given, settings
from hypothesis import strategies as st

from apps.feed.parsing import parse_feed, strip_tracking
from apps.feed.tests.factories import rss, rss_item
from shared.text import html_to_text

NOW = datetime(2026, 12, 15, tzinfo=UTC)
BASE_URL = "https://example.test/bai-viet"
SPEC_TRACKING_PREFIXES = ("utm_", "mtm_", "itm_")
SPEC_TRACKING_NAMES = (
    "vn_source",
    "vn_medium",
    "vn_campaign",
    "vn_campain",
    "vn_term",
    "vn_thumb",
    "vn_aid",
    "zarsrc",
    "gidzl",
    "fbclid",
    "gclid",
    "gclsrc",
    "dclid",
    "gbraid",
    "wbraid",
    "_gl",
    "srsltid",
    "msclkid",
    "twclid",
    "yclid",
    "ysclid",
    "mc_cid",
    "mc_eid",
    "_hsenc",
    "_hsmi",
    "mkt_tok",
)


def test_html_to_text_decodes_entities_and_keeps_word_boundaries() -> None:
    assert (
        html_to_text(
            "<p>  Tên &amp; &lt;chữ&gt; </p><style>ignored</style>"
            "<p>Đoạn <strong>hai</strong><br>ba</p><script>ignored</script>"
        )
        == "Tên & <chữ> Đoạn hai ba"
    )


def test_rss_is_plain_text_normalized_and_cut_to_field_limits() -> None:
    parsed = parse_feed(
        rss(
            f"""<item><title><![CDATA[<b>Ăn</b> {"a" * 310}]]></title>
            <description><![CDATA[<p>Tên&nbsp; &amp; <em>ý</em></p>
            <script>ignored</script><p>{"b" * 620}</p>]]></description>
            <link>https://example.test/bai</link>
            <guid isPermaLink="false">post-1</guid>
            <pubDate>Tue, 15 Dec 2026 09:12:00 +0700</pubDate></item>"""
        ),
        now=NOW,
    )
    assert parsed is not None
    (item,) = parsed.items
    assert item.key == "post-1"
    assert item.title.startswith("Ăn ")
    assert len(item.title) == 300
    assert item.title.endswith("…")
    assert item.summary.startswith("Tên & ý b")
    assert len(item.summary) == 600
    assert item.summary.endswith("…")
    assert "ignored" not in item.summary
    assert item.url == "https://example.test/bai"
    assert item.sort_at == item.published_at == datetime(2026, 12, 15, 2, 12, tzinfo=UTC)


def test_atom_prefers_published_and_uses_plain_content_as_summary() -> None:
    atom = b"""<feed xmlns="http://www.w3.org/2005/Atom"><title>Test</title>
    <entry><id>urn:fixture:1</id><title type="text">A &lt;b&gt; B</title>
    <published>2026-12-01T12:00:00+07:00</published><updated>2026-12-02T10:00:00Z</updated>
    <content type="text">  C &lt;D&gt;  &amp;amp; E </content></entry>
    <entry><id>urn:fixture:2</id><updated>2026-12-02T10:00:00Z</updated>
    <content type="html">&lt;p&gt;Second&lt;/p&gt;</content></entry></feed>"""
    parsed = parse_feed(atom, now=NOW)
    assert parsed is not None
    first, second = parsed.items
    assert (first.title, first.summary) == ("A <b> B", "C <D> & E")
    assert first.published_at == datetime(2026, 12, 1, 5, tzinfo=UTC)
    assert second.published_at == datetime(2026, 12, 2, 10, tzinfo=UTC)
    assert second.title == second.summary == "Second"


def test_rss_normalizes_a_decomposed_vietnamese_title_and_summary_to_nfc() -> None:
    composed = "Tiếng Việt"
    decomposed = normalize("NFD", composed)
    assert decomposed != composed
    parsed = parse_feed(rss(rss_item("one", title=decomposed, summary=decomposed)), now=NOW)
    assert parsed is not None
    (item,) = parsed.items
    assert (item.title, item.summary) == (composed, composed)


def test_fallback_key_title_link_and_date() -> None:
    description = "A" * 100
    body = rss(
        f"""<item><link>https://example.test/bai</link><description>{description}</description></item>
        <item><link>ftp://example.test/bai</link></item><item><title> </title></item>"""
    )
    parsed = parse_feed(body, now=NOW)
    assert parsed is not None
    first, second, third = parsed.items
    assert first.key == first.url == "https://example.test/bai"
    assert first.title == description[:80]
    assert second.url == ""
    assert third.key == sha256(b"\0").hexdigest()
    assert third.title == "(Không có tiêu đề)"
    assert third.published_at is None
    assert third.sort_at == NOW


def test_oversized_guids_remain_distinct_and_fit_the_key_field() -> None:
    prefix = "a" * 1_000
    body = rss(
        f'<item><guid isPermaLink="false">{prefix}x</guid></item>'
        f'<item><guid isPermaLink="false">{prefix}y</guid></item>'
    )
    parsed = parse_feed(body, now=NOW)
    assert parsed is not None
    first, second = parsed.items
    assert first.key != second.key
    assert all(len(item.key) <= 1_000 for item in parsed.items)


@pytest.mark.parametrize("body", [b"<html><title>Ordinary web page</title></html>", b""])
def test_ordinary_bytes_are_not_a_feed(body: bytes) -> None:
    assert parse_feed(body, now=NOW) is None


def test_empty_rss_is_still_a_feed() -> None:
    parsed = parse_feed(rss(), now=NOW)
    assert parsed is not None
    assert not parsed.items


def test_parser_never_passes_strings_to_feedparser(monkeypatch: pytest.MonkeyPatch) -> None:
    def unexpected_parse(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("Strings must never reach feedparser")

    monkeypatch.setattr("feedparser.parse", unexpected_parse)
    non_bytes: Any = "ordinary text supplied by the wrong adapter"
    assert parse_feed(non_bytes, now=NOW) is None


def test_parser_does_not_resolve_external_xml_references(monkeypatch: pytest.MonkeyPatch) -> None:
    import builtins
    import urllib.request

    original_open = builtins.open

    def unexpected_open(*args: Any, **kwargs: Any) -> None:
        raise AssertionError("The XML fixture must never resolve external resources")

    def guarded_open(file: Any, *args: Any, **kwargs: Any) -> Any:
        assert not str(file).endswith("absent-feed-test.xml")
        return original_open(file, *args, **kwargs)

    monkeypatch.setattr(urllib.request, "urlopen", unexpected_open)
    monkeypatch.setattr("builtins.open", guarded_open)
    monkeypatch.setattr("io.open", guarded_open)
    # The declaration uses a deliberately unavailable local resource.
    declaration = b'<!DOCTYPE rss [<!ENTITY fixture SYSTEM "file:///absent-feed-test.xml">]>'
    parsed = parse_feed(
        declaration
        + rss("<item><title>Ordinary article</title><description>&fixture;</description></item>"),
        now=NOW,
    )
    assert parsed is not None
    (item,) = parsed.items
    assert item.title == "Ordinary article"
    assert item.summary in {"", "&fixture;", "&fixture"}


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        (f"{BASE_URL}?utm_source=rss", BASE_URL),
        (f"{BASE_URL}?UTM_Source=x", BASE_URL),
        (f"{BASE_URL}?id=5&utm_medium=a&page=2", f"{BASE_URL}?id=5&page=2"),
        (f"{BASE_URL}#vn_source=Home&vn_medium=Item-1", BASE_URL),
        (f"{BASE_URL}?utm_source=rss#vn_source=Home&vn_medium=Item-1", BASE_URL),
        (f"{BASE_URL}?id=5&utm_source=rss#phan-2&vn_source=Home", f"{BASE_URL}?id=5#phan-2"),
        (f"{BASE_URL}?zarsrc=30&utm_source=zalo&gidzl=x", BASE_URL),
        (f"{BASE_URL}?fbclid=x#phan-2", f"{BASE_URL}#phan-2"),
        (f"{BASE_URL}?utm%5Fsource=x", BASE_URL),
        (f"{BASE_URL}#vn%5Fsource=Home", BASE_URL),
        (f"{BASE_URL}?fbclid", BASE_URL),
        (f"{BASE_URL}?id=5&utm_source", f"{BASE_URL}?id=5"),
        (f"{BASE_URL}#vn_aid", BASE_URL),
        *[(f"{BASE_URL}?{name}=1", BASE_URL) for name in SPEC_TRACKING_NAMES],
        *[(f"{BASE_URL}#{name}=1", BASE_URL) for name in SPEC_TRACKING_NAMES],
        *[(f"{BASE_URL}?{prefix}x=1", BASE_URL) for prefix in SPEC_TRACKING_PREFIXES],
        *[(f"{BASE_URL}#{prefix}x=1", BASE_URL) for prefix in SPEC_TRACKING_PREFIXES],
    ],
)
def test_strip_tracking_removes_known_tracking_parts(raw: str, expected: str) -> None:
    assert strip_tracking(raw) == expected


@pytest.mark.parametrize(
    "url",
    [
        f"{BASE_URL}?id=5",
        f"{BASE_URL}?ref=home",
        f"{BASE_URL}#phan-2",
        f"{BASE_URL}?q=utm_source",
        f"{BASE_URL}?a=1&&b=%C4%91",
        f"{BASE_URL}?",
        "https://example.test/utm_source=1/bai-viet",
        f"{BASE_URL}?myutm_source=1",
    ],
)
def test_strip_tracking_leaves_other_links_unchanged_to_the_letter(url: str) -> None:
    assert strip_tracking(url) == url


_URL_PART_NAMES = st.sampled_from(
    [
        "id",
        "page",
        "ref",
        "q",
        "utm_source",
        "UTM%5FMedium",
        "vn_source",
        "fbclid",
        "zarsrc",
        "myutm_source",
        "",
    ]
)
_URL_VALUES = st.sampled_from(["1", "rss", "%C4%91", "utm_source", "", None])
_SECTION = st.lists(
    st.builds(
        lambda name, value: name if value is None else f"{name}={value}",
        _URL_PART_NAMES,
        _URL_VALUES,
    ),
    max_size=5,
).map("&".join)
_STRUCTURED_URLS = st.builds(
    lambda query, fragment: (
        BASE_URL
        + ("" if query is None else f"?{query}")
        + ("" if fragment is None else f"#{fragment}")
    ),
    st.one_of(st.none(), _SECTION),
    st.one_of(st.none(), _SECTION),
)


@settings(max_examples=100, deadline=None)
@given(url=st.one_of(_STRUCTURED_URLS, st.text(max_size=60)))
def test_strip_tracking_is_idempotent(url: str) -> None:
    once = strip_tracking(url)
    assert strip_tracking(once) == once


_SAFE_TOKEN = st.text(
    alphabet="abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789-_.",
    min_size=1,
    max_size=12,
)
_NON_TRACKING_NAME = _SAFE_TOKEN.filter(
    lambda name: (
        name.lower() not in SPEC_TRACKING_NAMES
        and not name.lower().startswith(SPEC_TRACKING_PREFIXES)
    )
)


@settings(max_examples=100, deadline=None)
@given(
    pairs=st.lists(st.tuples(_NON_TRACKING_NAME, _SAFE_TOKEN), min_size=1, max_size=5),
)
def test_strip_tracking_preserves_query_of_non_tracking_names(
    pairs: list[tuple[str, str]],
) -> None:
    url = BASE_URL + "?" + "&".join(f"{name}={value}" for name, value in pairs)
    assert strip_tracking(url) == url


def test_parsed_feed_strips_link_normalizes_fallback_key_and_keeps_entry_id() -> None:
    body = rss(
        """<item>
            <guid isPermaLink="false">https://example.test/id?utm_source=keep</guid>
            <title>Có id</title>
            <link>https://example.test/post?id=5&amp;utm_source=rss#vn_source=Home</link>
        </item>""",
        """<item>
            <title>Không có id 1</title>
            <link>https://example.test/post?utm_campaign=a</link>
        </item>""",
        """<item>
            <title>Không có id 2</title>
            <link>https://example.test/post?utm_campaign=b</link>
        </item>""",
        """<item>
            <title>Link bị từ chối</title>
            <link>ftp://example.test/post?utm_source=rss</link>
        </item>""",
    )
    parsed = parse_feed(body, now=NOW)
    assert parsed is not None
    with_id, no_id_a, no_id_b, refused = parsed.items
    assert with_id.url == "https://example.test/post?id=5"
    assert with_id.key == "https://example.test/id?utm_source=keep"
    assert no_id_a.url == no_id_b.url == "https://example.test/post"
    assert no_id_a.key == no_id_b.key == "https://example.test/post"
    assert refused.url == ""
    assert refused.key == "ftp://example.test/post?utm_source=rss"
