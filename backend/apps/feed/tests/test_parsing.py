from datetime import UTC, datetime
from hashlib import sha256
from typing import Any
from unicodedata import normalize

import pytest

from apps.feed.parsing import parse_feed
from apps.feed.tests.factories import rss, rss_item
from shared.text import html_to_text

NOW = datetime(2026, 12, 15, tzinfo=UTC)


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
