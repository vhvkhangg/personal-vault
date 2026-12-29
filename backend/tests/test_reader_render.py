import re
import time
from typing import Any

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


EVERY_WORDING = (
    "[[Lost]] [[Page#Gone]] [x](a.pdf) ![x](https://example.com/a.png) ![[a.png]] "
    "![[Page]] ![[Page#Gone]] ![[Lost]]"
)


def _every_wording(**more: Any) -> str:
    missing = markdown.RenderLink(markdown.LinkState.MISSING_PAGE)
    no_heading = markdown.RenderLink(markdown.LinkState.MISSING_HEADING, TARGET)
    other = markdown.RenderLink(markdown.LinkState.OTHER_FILE)
    page = markdown.RenderLink(markdown.LinkState.RESOLVED, TARGET)
    links = [missing, no_heading, other, other, page, no_heading, missing]
    return markdown.render_page(EVERY_WORDING, page_id=PAGE, links=links, **more)


def _expected_wordings(texts: tuple[str, str, str, str, str, str]) -> str:
    missing, heading, other, image, file, mark = texts
    gone = f'missing-heading" title="{heading}" rel="noopener noreferrer">Page &gt; Gone</a>'
    lost = f'<span class="missing-link" title="{missing}">Lost</span>'
    return (
        f'<p>{lost} <a href="{TARGET}" class="internal-link {gone} '
        f'<span class="file-link" title="{other}">x</span> '
        f'<span class="remote-image" title="{image}">x</span> '
        f'<span class="file-embed">{file}</span> '
        f'<a href="{TARGET}" class="internal-link embed-link" rel="noopener noreferrer">Page</a>'
        f'{mark} <a href="{TARGET}" class="internal-link embed-link {gone}{mark} {lost}</p>'
    )


def test_render_uses_the_words_of_the_reader_unless_told_others() -> None:
    assert _every_wording() == _expected_wordings(
        (
            "Không có trang này",
            "Trang có, heading không có",
            "Tệp không phải trang; mở trong Obsidian để xem.",
            "Ảnh ngoài vault, app không tải.",
            "Tệp a.png: mở trong Obsidian để xem.",
            "",
        )
    )
    others = markdown.RenderTexts(
        missing_page="Một",
        missing_heading="Hai",
        other_file="Ba",
        remote_image="Bốn",
        file_embed="Năm {name}",
        embed_mark=" (sáu)",
    )
    assert _every_wording(texts=others) == _expected_wordings(
        ("Một", "Hai", "Ba", "Bốn", "Năm a.png", " (sáu)")
    )


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("[[Old]]", "New &lt;1&gt;"),
        ("[[Old#Part]]", "New &lt;1&gt; &gt; Part"),
        ("[[Old|word]]", "word"),
        ("![[Old]]", "New &lt;1&gt;"),
        ("[word](Old.md)", "word"),
    ],
)
def test_render_puts_the_title_of_a_link_in_place_of_the_typed_target(
    source: str, expected: str
) -> None:
    link = markdown.RenderLink(markdown.LinkState.RESOLVED, TARGET, title="New <1>")
    assert f">{expected}</a>" in markdown.render_page(source, page_id=PAGE, links=[link])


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


def _render(source: str) -> str:
    """Render with every vault link pointing at a page of its own, in order."""
    links = [
        markdown.RenderLink(markdown.LinkState.RESOLVED, f"{TARGET}-{n}")
        for n, _ in enumerate(markdown.parse_page(source).links)
    ]
    return markdown.render_page(source, page_id=PAGE, links=links)


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("một ==chữ== sáng", "<p>một <mark>chữ</mark> sáng</p>"),
        ("==a== và ==b==", "<p><mark>a</mark> và <mark>b</mark></p>"),
        ("==**a** b==", "<p><mark><strong>a</strong> b</mark></p>"),
        ("**==a== b**", "<p><strong><mark>a</mark> b</strong></p>"),
        ("## A ==b==", '<h2 id="h-1">A <mark>b</mark></h2>'),
        ("==a===", "<p><mark>a</mark>=</p>"),
        ("==a\nb==c==", "<p>==a\nb<mark>c</mark></p>"),
        ("他说==「走吧」==然后", "<p>他说<mark>「走吧」</mark>然后</p>"),
        ("==你好。==他说", "<p><mark>你好。</mark>他说</p>"),
        ("(==chữ==)", "<p>(<mark>chữ</mark>)</p>"),
        ("==chữ==.", "<p><mark>chữ</mark>.</p>"),
        ('"==chữ=="', '<p>"<mark>chữ</mark>"</p>'),
        ("==**đậm**==", "<p><mark><strong>đậm</strong></mark></p>"),
        ("(==a==) (==b==)", "<p>(<mark>a</mark>) (<mark>b</mark>)</p>"),
    ],
)
def test_render_highlights(source: str, expected: str) -> None:
    assert _render(source) == expected


def test_render_highlight_around_a_link_in_a_cell_and_in_a_callout_title() -> None:
    link = f'<a href="{TARGET}-0" class="internal-link" rel="noopener noreferrer">A</a>'
    assert _render("==x [[A]]==") == f"<p><mark>x {link}</mark></p>"
    assert "<td><mark>b</mark></td>" in _render("| A |\n| - |\n| ==b== |")
    assert '<div class="callout-title">T <mark>u</mark></div>' in _render("> [!note] T ==u==")


@pytest.mark.parametrize(
    "source",
    [
        "a == b and c == d",
        "== a ==",
        "==a ==",
        "====",
        "x ==== y",
        "a == b",
        "a !== b, c !== d",
        "a====b==c",
        "==a",
        "`==a==`",
        "$==a==$",
        "```\n==a==\n```",
        "==a\nb==",
        "==a  \nb==",
        "==a\n**b ==c** d==",
        r"\==a==",
    ],
)
def test_render_leaves_other_equals_signs_as_text(source: str) -> None:
    result = _render(source)

    assert "<mark>" not in result
    assert result.count("=") - result.count('="') == source.count("=")


def test_a_line_of_equals_signs_under_a_text_is_still_a_heading() -> None:
    assert _render("Tên\n===") == '<h1 id="h-1">Tên</h1>'


@pytest.mark.parametrize(
    ("source", "expected"),
    [
        ("- [ ] a\n- [x] b\n- [X] c", ["☐ a", "☑ b", "☑ c"]),
        ("1. [ ] a\n2. [x] b", ["☐ a", "☑ b"]),
        ("- [ ] a\n  - [x] b", ["☐ a", "☑ b"]),
        ("- [x] **b**\n\n  [ ] later", ["☑ <strong>b</strong>", "[ ] later"]),
        ("> - [ ] a", ["☐ a"]),
        ("- [ ] ==a==", ["☐ <mark>a</mark>"]),
    ],
)
def test_render_tasks(source: str, expected: list[str]) -> None:
    result = _render(source)

    assert all(text in result for text in expected)
    assert result.count("☐") + result.count("☑") == sum(text[0] in "☐☑" for text in expected)


@pytest.mark.parametrize(
    "source",
    [
        "- [ ]a",
        "- [ ]",
        "- [-] a",
        "[ ] a",
        "- a [ ] b",
        "- # [ ] a",
        r"- \[ ] a",
        "- `[ ] a`",
        "- [x](https://example.com) a",
    ],
)
def test_render_leaves_other_brackets_in_lists(source: str) -> None:
    result = _render(source)

    assert "☐" not in result
    assert "☑" not in result


def test_render_a_footnote_used_twice() -> None:
    assert _render("a[^n] b[^n]\n\n[^n]: Note") == (
        '<p>a<sup class="footnote-ref"><a href="#fn1" id="fnref1" rel="noopener noreferrer">[1]</a>'
        '</sup> b<sup class="footnote-ref">'
        '<a href="#fn1" id="fnref1:1" rel="noopener noreferrer">[1:1]</a></sup></p>\n'
        '<hr>\n<section class="footnotes">\n<ol class="footnotes-list">\n'
        '<li id="fn1" class="footnote-item"><p>Note'
        ' <a href="#fnref1" class="footnote-backref" rel="noopener noreferrer">↩︎</a>'
        ' <a href="#fnref1:1" class="footnote-backref" rel="noopener noreferrer">↩︎</a></p>\n'
        "</li>\n</ol>\n</section>"
    )


def test_render_long_and_inline_footnotes_with_their_links_in_order() -> None:
    result = _render(
        "[[A]] x[^1] y^[in ==[[D]]==] [[B]]\n\n[^1]: First [[C]]\n\n    Second\n\n    - [ ] item\n"
    )

    text, notes = result.split('<section class="footnotes">')
    first, second = notes.split('<li id="fn2"')
    assert re.findall(r"-(\d)\" class=\"internal-link\"[^>]*>(\w)", result) == [
        ("0", "A"),
        ("1", "B"),
        ("2", "C"),
        ("3", "D"),
    ]
    assert text.index('id="fnref1"') < text.index('id="fnref2"')
    assert first.index("First") < first.index("<p>Second</p>") < first.index("☐ item")
    assert first.count("footnote-backref") == 1
    assert "in <mark><a" in second
    assert second.count("footnote-backref") == 1


def test_render_leaves_out_what_only_an_unused_definition_mentions() -> None:
    result = _render(
        "[^x]: Hidden [[Ghost]] ^[inner] [^y] [^x]\n[^y]: Also hidden\n[^z]: Shown\n\nText[^z]"
    )

    assert "idden" not in result
    assert "Ghost" not in result
    assert "inner" not in result
    assert re.findall(r'id="(\w+)"', result) == ["fnref1", "fn1"]
    assert "[1]</a>" in result
    assert _render("Text\n\n[^x]: Hidden") == "<p>Text</p>"


def test_render_numbers_footnotes_as_the_text_refers_to_them() -> None:
    result = _render("[^a]: A note, see[^b]\n[^b]: B note\n\nText[^a] and[^c]\n\n[^c]: C note")

    notes = result.split("<section")[1]
    assert notes.index("A note") < notes.index("C note") < notes.index("B note")
    assert re.findall(r'id="fnref(\d)"', result) == ["1", "2", "3"]


def test_render_keeps_the_text_around_a_definition_inside_a_definition() -> None:
    result = _render("x[^a] y[^b]\n\n[^a]: One\n\n    > [^b]: Two\n    >\n    > Three\n\n    Four")

    _, first, second = result.split("<li ")
    assert first.index("One") < first.index("<blockquote>") < first.index("Three")
    assert first.index("</blockquote>") < first.index("Four")
    assert "Two" in second


@pytest.mark.parametrize(
    ("source", "link"),
    [
        ("[Tên[^1]](Page.md)", f'<a href="{TARGET}-0" class="internal-link"'),
        ("[Tên[^1]](https://a.b)", '<a href="https://a.b" class="external-link"'),
        ("[[Page|Tên]][^1]", f'<a href="{TARGET}-0" class="internal-link"'),
    ],
)
def test_render_a_reference_in_or_behind_a_link(source: str, link: str) -> None:
    result = _render(f"{source}\n\n[^1]: Note")

    assert re.search(re.escape(link) + "[^>]*>Tên", result)
    assert result.count(">[1]</a>") == 1
    assert result.count("Note") == 1
    assert "](" not in result


def test_render_an_image_with_a_reference_in_its_text() -> None:
    result = _render("![Tên[^1]](a.png) x[^1]\n\n[^1]: Note")

    assert "Tệp a.png: mở trong Obsidian để xem." in result
    assert result.count("Note") == 1


def test_a_reference_whose_label_holds_a_bracket_still_ends_an_inline_footnote() -> None:
    result = _render("x^[in [^a[b] out]\n\n[^a[b]: Note")

    assert "[^" not in result
    assert result.count('class="footnote-item"') == 2


@pytest.mark.parametrize(
    "above", ["> [!note] T\n> body[^1]", "> body[^1]", "| A |\n| - |\n| b[^1] |", "- a[^1]"]
)
def test_render_a_definition_right_under_another_block(above: str) -> None:
    result = _render(f"{above}\n[^1]: Note")

    text, notes = result.split('<section class="footnotes">')
    assert "[^1]" not in result
    assert "Note" not in text
    assert "Note" in notes


@pytest.mark.parametrize(
    "definitions",
    ["[^1]: One\n\nmiddle\n\n[^1]: Two", "[^1]: One\n\n    > [^1]: Two\n\n    Three"],
)
def test_render_shows_every_definition_of_one_label_in_the_order_written(definitions: str) -> None:
    result = _render(f"a[^1]\n\n{definitions}")

    notes = result.split('<section class="footnotes">')[1]
    assert re.findall("One|Two|Three", notes) == re.findall("One|Two|Three", definitions)
    assert result.count('class="footnote-item"') == 1


@pytest.mark.parametrize(("length", "notes"), [(1_000, 1), (1_001, 0)])
def test_a_label_over_a_thousand_characters_stays_text(length: int, notes: int) -> None:
    label = "a" * length
    result = _render(f"x[^{label}]\n\n[^{label}]: Note")

    assert result.count("Note") == notes
    assert (f"[^{label}]" in result) == (not notes)


@pytest.mark.parametrize(
    "source",
    [
        "[x](javascript:a[^1])\n\n[^1]: Note",
        "![x[^1]](javascript:a)\n\n[^1]: Note",
        "[x](javascript:a^[Note])",
    ],
)
def test_render_keeps_a_note_that_only_a_blocked_address_mentions(source: str) -> None:
    assert "Note" in markdown.page_sections(source)[-1].text
    assert "Note" in _render(source).split('<section class="footnotes">')[1]


def test_render_still_shows_a_blocked_link_as_its_text_beside_a_footnote() -> None:
    result = _render("[x](javascript:void) y[^1]\n\n[^1]: Note")

    assert "<p>x y<sup" in result
    assert "Note" in result


@pytest.mark.parametrize("source", ["a[^1] b", "`[^1]`\n\n[^1]: Note", "![x^[note]](https://a.b)"])
def test_render_without_a_footnote_that_is_referred_to(source: str) -> None:
    result = _render(source)

    assert "footnote" not in result
    assert "[^1]" in result or "remote-image" in result


@given(
    st.lists(
        st.tuples(
            st.sampled_from(
                [
                    "# H [[A]]",
                    "Setext ==h==\n===",
                    "[[A|a]] ==b [[B]]==",
                    "[A](B.md) ==c",
                    "d== e",
                    "[x [[J]]](javascript:void)",
                    "> [!TIP] ==[[G]]==[^1]\n> [ ] body^[[[K]]]",
                    "> - [x] [[Q]]",
                    "%%[[E]]%%",
                    "%%",
                    "`[[D]] ==x==`",
                    "```\n[^1]: [[F]]\n```",
                    "- [ ] [[T]]\n- [x] t[^2]",
                    "  - [X] ^[n ^[[[N]] ==m==]]",
                    "| X[^1] |\n| - |\n| ==[[C\\|c]]==^[[[D]]] |",
                    "text[^1] and[^2] and[^3]",
                    "[link[^1]](L.md) [w[^3]](https://a.b)",
                    "[y](javascript:a[^2])",
                    "[^1]: Again [[R]]",
                    "[^1]: One [[O]]\n\n    ## In one",
                    "[^2]: # Two\n    [^1] [^2]",
                    "    > [^3]: Three [[P]]\n    > more",
                    "![alt ^[[[I]]]](Pic.png)",
                ]
            ),
            st.sampled_from(["\n", "\n\n"]),
        ),
        max_size=20,
    )
)
def test_all_readers_of_a_page_agree_on_its_links_and_headings(
    blocks: list[tuple[str, str]],
) -> None:
    source = "".join(block + gap for block, gap in blocks)
    headings = [heading.order for heading in markdown.parse_page(source).headings]

    result = _render(source)

    assert [int(n) for n in re.findall(r'<h\d id="h-(\d+)"', result)] == headings
    assert [section.heading for section in markdown.page_sections(source)] == [None, *headings]
    assert _render(source) == result
    ids = re.findall(r' id="([^"]+)"', result)
    assert len(ids) == len(set(ids))
    assert set(re.findall(r'href="#(fn[^"]+)"', result)) == {i for i in ids if i.startswith("fn")}


def _assert_read_in_seconds(source: str) -> None:
    start = time.monotonic()
    _render(source)
    assert time.monotonic() - start < 30


@pytest.mark.parametrize("before", ["", "[^1]: Note\n\n"])
@pytest.mark.parametrize("piece", ["=", "==a", "[^", "^[", "- [ ] ", "- [ ] a\n", "a^[b]"])
def test_long_runs_of_markup_are_read_in_seconds(piece: str, before: str) -> None:
    _assert_read_in_seconds(before + (piece * 200_000)[:200_000])


def test_a_long_run_of_references_closed_at_the_far_end_is_read_in_seconds() -> None:
    _assert_read_in_seconds("[^1]: Note\n\n" + "[^" * 100_000 + "]")


def test_sanitize_keeps_only_the_footnotes_own_ids_and_classes() -> None:
    result = markdown.sanitize_html(
        '<ul><li id="x">1</li><li id="h-1">2</li><li id="fn2" class="footnote-item module">3</li>'
        '</ul><a id="h-1">4</a><a id="fnref2:1" class="footnote-backref module">5</a>'
        '<a id="fnref1:x">6</a><h1 id="fn1">7</h1><section onclick="x()">8</section>'
        '<section class="module callout">9</section>'
        '<section class="footnotes" id="fn1">10</section><input type="checkbox">'
        '<sup class="footnote-ref math">11</sup>'
        '<ol class="footnotes-list footnotes"><li>12</li></ol><div class="footnotes">13</div>'
    )

    assert result == (
        '<ul><li>1</li><li>2</li><li id="fn2" class="footnote-item">3</li></ul>'
        '<a rel="noopener noreferrer">4</a>'
        '<a id="fnref2:1" class="footnote-backref" rel="noopener noreferrer">5</a>'
        '<a rel="noopener noreferrer">6</a><h1>7</h1><section>8</section>'
        '<section>9</section><section class="footnotes">10</section>'
        '<sup class="footnote-ref">11</sup>'
        '<ol class="footnotes-list"><li>12</li></ol><div>13</div>'
    )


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
