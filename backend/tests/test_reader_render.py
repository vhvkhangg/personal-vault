import re

import pytest
from hypothesis import given
from hypothesis import strategies as st

from shared import markdown

PAGE = "01900000-0000-7000-8000-000000000001"
TARGET = "01900000-0000-7000-8000-000000000002"


@pytest.mark.parametrize(
    ("source", "state", "page", "heading", "expected"),
    [
        ("[[Page]]", "resolved", TARGET, None, f'href="{TARGET}"'),
        ("[[Page#Title]]", "resolved", TARGET, 2, f'href="{TARGET}#h-2"'),
        ("[[#Title]]", "resolved", PAGE, 1, 'href="#h-1"'),
        (
            "[[Page#Title]]",
            "missing_heading",
            TARGET,
            None,
            'class="internal-link missing-heading" title="Trang có, heading không có"',
        ),
        (
            "[[Lost]]",
            "missing_page",
            None,
            None,
            '<span class="missing-link" title="Không có trang này">Lost</span>',
        ),
        (
            "[[Chart.base]]",
            "other_file",
            None,
            None,
            '<span class="file-link" title="Tệp không phải trang; mở trong Obsidian để xem.">',
        ),
        ("![[Page]]", "resolved", TARGET, None, 'class="internal-link embed-link"'),
        (
            "![[Chart.base]]",
            "other_file",
            None,
            None,
            '<span class="file-embed">Tệp Chart.base: mở trong Obsidian để xem.</span>',
        ),
        (
            "![alt](a%20b.jpg)",
            "missing_page",
            None,
            None,
            '<span class="file-embed">Tệp a b.jpg: mở trong Obsidian để xem.</span>',
        ),
        ("[[Plan#Section|Alias]]", "resolved", TARGET, None, ">Alias</a>"),
        ("[[Plan#Section]]", "resolved", TARGET, 1, ">Plan &gt; Section</a>"),
        ("[[#Section]]", "resolved", PAGE, 1, ">Section</a>"),
        ("[**Caption**](Plan.md)", "resolved", TARGET, None, "><strong>Caption</strong></a>"),
    ],
)
def test_render_represents_each_vault_link_state(
    source: str, state: str, page: str | None, heading: int | None, expected: str
) -> None:
    link = markdown.RenderLink(markdown.LinkState(state), page, heading)
    result = markdown.render_page(source, page_id=PAGE, links=[link])

    assert expected in result
    if state in {"missing_page", "other_file"}:
        assert "href=" not in result


@pytest.mark.parametrize("url", ["https://example.com/a", "data:image/png;base64,aaaa"])
def test_render_remote_images_as_alt_text_only(url: str) -> None:
    result = markdown.render_page(f"![**Alt**]({url})", page_id=PAGE, links=[])

    assert '<span class="remote-image" title="Ảnh ngoài vault, app không tải.">Alt</span>' in result
    assert url not in result


@pytest.mark.parametrize(
    "url", ["http://example.com/a", "https://example.com/a", "mailto:a@example.com"]
)
def test_render_external_links_open_in_a_new_tab(url: str) -> None:
    result = markdown.render_page(f"[X]({url})", page_id=PAGE, links=[])

    assert f'href="{url}" class="external-link" target="_blank" rel="noopener noreferrer"' in result


@pytest.mark.parametrize("url", ["obsidian://open", "file:///notes.md", "javascript:void%280%29"])
def test_render_other_link_schemes_as_text(url: str) -> None:
    result = markdown.render_page(f"[**Caption**]({url})", page_id=PAGE, links=[])

    assert result.strip() == "<p><strong>Caption</strong></p>"


def test_render_counts_headings_and_omits_frontmatter_and_comments() -> None:
    result = markdown.render_page(
        "---\nkey: hidden\n---\n# One\n%%\n## Hidden\n%%\nThree\n-----\n`, code` %%hidden%%",
        page_id=PAGE,
        links=[],
    )

    assert '<h1 id="h-1">One</h1>' in result
    assert '<h2 id="h-2">Three</h2>' in result
    assert "hidden" not in result.casefold()


def test_render_escapes_math_and_mermaid() -> None:
    result = markdown.render_page(
        "$x<y&z$\n\n$$\nx<y&z\n$$\n\n```Mermaid\nx<y&z\n```", page_id=PAGE, links=[]
    )

    assert '<span class="math math-inline">x&lt;y&amp;z</span>' in result
    assert '<div class="math math-block">x&lt;y&amp;z</div>' in result
    assert '<pre class="mermaid">x&lt;y&amp;z\n</pre>' in result


def test_render_fences_and_table_alignment() -> None:
    result = markdown.render_page(
        "```C++ title\nx\n```\n\n```bad/name\ny\n```\n\n| A |\n| :-: |\n| b |",
        page_id=PAGE,
        links=[],
    )

    assert '<code class="language-c++">x\n</code>' in result
    assert "<code>y\n</code>" in result
    assert '<th style="text-align:center">A</th>' in result


def test_double_dollar_math_inside_text_stays_in_one_paragraph() -> None:
    result = markdown.render_page("Before $$x<y&z$$ after.", page_id=PAGE, links=[])

    assert result == '<p>Before <span class="math math-block">x&lt;y&amp;z</span> after.</p>'


def test_render_ordered_lists_keep_their_starting_number() -> None:
    result = markdown.render_page("1. a\n\nParagraph\n\n3. c", page_id=PAGE, links=[])

    assert re.search(r'<ol start="3">\s*<li>c</li>\s*</ol>', result)


def test_sanitize_keeps_only_ascii_digits_in_the_ordered_list_start() -> None:
    result = markdown.sanitize_html('<ol start="-1"><li>x</li></ol><ol start="3"><li>y</li></ol>')

    assert result == '<ol><li>x</li></ol><ol start="3"><li>y</li></ol>'


@pytest.mark.parametrize(("source", "count"), [("[[Page]]", 0), ("text", 1)])
def test_render_rejects_a_different_link_count(source: str, count: int) -> None:
    with pytest.raises(ValueError, match=r"Expected .* indexed links"):
        markdown.render_page(
            source,
            page_id=PAGE,
            links=[markdown.RenderLink(markdown.LinkState.MISSING_PAGE)] * count,
        )


@given(
    st.lists(
        st.sampled_from(
            [
                "[[A|a]]",
                "[A](B.md)",
                "![[C]]",
                "`[[D]]`",
                "%%[[E]]%%",
                "[X](https://example.com)",
                "| X |\n| - |\n| [[F\\|f]] |",
                "> [!TIP] [[G]]",
            ]
        ),
        max_size=25,
    )
)
def test_render_link_order_matches_parser(blocks: list[str]) -> None:
    source = "\n\n".join(blocks)
    destinations = [
        (f"{TARGET}-{n}", link.target) for n, link in enumerate(markdown.parse_page(source).links)
    ]
    links = [markdown.RenderLink(markdown.LinkState.RESOLVED, page) for page, _ in destinations]
    expected_labels = {"A": "a", "B.md": "A", "C": "C", "F": "f", "G": "G"}

    result = markdown.render_page(source, page_id=PAGE, links=links)

    assert re.findall(r'href="(019[^\"]+)"[^>]*>([^<]+)</a>', result) == [
        (page, expected_labels[target]) for page, target in destinations
    ]


@pytest.mark.parametrize(
    ("marker", "opening", "title"),
    [
        (
            "[!TiP] **Title**",
            '<div class="callout" data-callout="tip">',
            '<div class="callout-title"><strong>Title</strong></div>',
        ),
        (
            "[!faq]-",
            '<details class="callout" data-callout="faq">',
            '<summary class="callout-title">Faq</summary>',
        ),
        (
            "[!warning]+",
            '<details class="callout" data-callout="warning" open="">',
            '<summary class="callout-title">Warning</summary>',
        ),
        (
            "[!bad_type]",
            '<div class="callout" data-callout="note">',
            '<div class="callout-title">Note</div>',
        ),
        (
            r"[!a\_b] Title",
            '<div class="callout" data-callout="note">',
            '<div class="callout-title">Title</div>',
        ),
        (
            f"[!{'x' * 41}]",
            '<div class="callout" data-callout="note">',
            '<div class="callout-title">Note</div>',
        ),
    ],
)
def test_render_callout_fold_type_and_title(marker: str, opening: str, title: str) -> None:
    result = markdown.render_page(f"> {marker}", page_id=PAGE, links=[])

    assert opening in result
    assert title in result
    assert '<div class="callout-content"></div>' in result


def test_render_nested_callouts_keep_title_links_and_ordinary_quotes() -> None:
    result = markdown.render_page(
        "> [!NOTE] [[Page]]\n> Parent\n>\n>> [!tip]\n>> Child\n\n> Ordinary",
        page_id=PAGE,
        links=[markdown.RenderLink(markdown.LinkState.RESOLVED, TARGET)],
    )

    assert f'<div class="callout-title"><a href="{TARGET}"' in result
    assert result.index("Parent") < result.index('data-callout="tip"') < result.index("Child")
    assert "<blockquote>\n<p>Ordinary</p>\n</blockquote>" in result


def test_render_empty_blockquote_without_a_callout_marker() -> None:
    result = markdown.render_page(">", page_id=PAGE, links=[])

    assert re.fullmatch(r"<blockquote>\s*</blockquote>", result)


def test_render_preserves_a_quote_with_an_escaped_opening_bracket() -> None:
    result = markdown.render_page(r"> \[!tip] Title", page_id=PAGE, links=[])

    assert "<blockquote>\n<p>[!tip] Title</p>\n</blockquote>" in result


def test_render_returns_empty_html_for_a_page_of_only_comments() -> None:
    assert markdown.render_page("<!-- hidden -->\n\n%% hidden %%\n", page_id=PAGE, links=[]) == ""


def test_sanitize_filters_tags_attributes_and_styles() -> None:
    result = markdown.sanitize_html(
        '<!-- hidden --><script>code</script><iframe src="https://example.com"></iframe>'
        '<img src="https://example.com/pixel" onerror="alert(1)">'
        '<a href="javascript:void(0)" target="other" onclick="alert(1)">x</a>'
        '<a href="https://example.com" target="_blank">y</a>'
        '<div id="foreign" data-callout="BAD" class="callout foreign" '
        'style="display:flex;gap:4px;position:fixed;background:url(https://example.com/x)">'
        '<span style="color:red">Content</span></div>'
        '<h1 id="foreign">One</h1><h2 id="h-3">Three</h2><div data-callout="tip-2">Z</div>'
    )

    assert re.search(r'<div\b(?=[^>]*class="callout")(?=[^>]*style="display:flex;gap:4px")', result)
    assert '<span style="color:red">Content</span>' in result
    assert '<h1>One</h1><h2 id="h-3">Three</h2>' in result
    assert 'data-callout="tip-2"' in result
    assert '<a href="https://example.com" target="_blank" rel="noopener noreferrer">' in result
    for forbidden in (
        "hidden",
        "code",
        "iframe",
        "<img",
        "onerror",
        "onclick",
        "javascript:",
        "foreign",
        "BAD",
        "position",
        "url(",
        'target="other"',
    ):
        assert forbidden not in result
