import pytest

from shared.markdown import ParsedHeading, ParsedLink, heading_key, parse_page


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("# No metadata", {}),
        ("---\n---\n", {}),
        (
            "---\nchapter: 003\ndate: 2026-01-02\ncanon: true\nempty:\n"
            'explicit: null\nshort: ~\nquoted: "null"\n'
            "tags: [draft, 2]\ncontext: {setting: moons, note: null}\n---\n",
            {
                "chapter": "003",
                "date": "2026-01-02",
                "canon": "true",
                "empty": None,
                "explicit": None,
                "short": None,
                "quoted": "null",
                "tags": ["draft", "2"],
                "context": {"setting": "moons", "note": None},
            },
        ),
    ],
)
def test_frontmatter_keeps_written_scalars_and_structure(
    text: str, expected: dict[str, object]
) -> None:
    page = parse_page(text)
    assert page.frontmatter == expected
    assert page.problems == ()


@pytest.mark.parametrize(
    ("yaml", "problem"),
    [
        ("good: yes\nbroken: [", "Frontmatter lỗi ở dòng 3."),
        ("- item", "Frontmatter không phải dạng “khóa: giá trị”."),
        ("? [1, 2]\n: value", "Frontmatter không phải dạng “khóa: giá trị”."),
        ("anchor: &a [*a]", "Frontmatter dùng &/* của YAML; app bỏ qua frontmatter này."),
        ("alias: *unknown", "Frontmatter dùng &/* của YAML; app bỏ qua frontmatter này."),
        (
            'seed: &a ["word", "word"]\nsecond: &b [*a, *a]\nthird: [*b, *b]',
            "Frontmatter dùng &/* của YAML; app bỏ qua frontmatter này.",
        ),
    ],
)
def test_bad_yaml_keeps_the_rest_of_the_page(yaml: str, problem: str) -> None:
    page = parse_page(f"---\n{yaml}\n---\n# Heading\n[[Still read]]\n")
    assert page.problems == (problem,)
    assert page.frontmatter == {}
    assert page.headings[0].text == "Heading"
    assert page.links[0].target == "Still read"


def test_headings_use_inline_plain_text_and_original_file_lines() -> None:
    page = parse_page(
        "---\nstatus: draft\n---\n"
        "## A **bold** `word` [[Link|Alias]]\n\n"
        "A ~~setext~~ heading\n===\n\n"
        "```md\n# In code\n```\n\n"
        "$$\n# In math\n$$\n\n%%\n# In a comment\n%%\n"
        "### [[#Here]] and [[There]]\n"
    )
    assert page.headings == (
        ParsedHeading(1, 2, "A bold word Alias", 4),
        ParsedHeading(2, 1, "A setext heading", 6),
        ParsedHeading(3, 3, "Here and There", 20),
    )


def test_wikilinks_and_markdown_destinations_keep_order_and_line() -> None:
    page = parse_page(
        "[[Page]] [[Page|Alias]] [[Page#Section]] [[#Here]] #tag\r\n"
        "next [[Page#H1#H2]] [[Page#^block]] ![[Draw.canvas]]\n"
        "[Name](Sub/My%20Page.md#Heading%20Text) ![Image](a%20b.png)\n"
        "[Web](https://example.invalid) [Mail](mailto:test@example.invalid)\n"
        "[Encoded](A%23B.md#H%23X)\n"
        "[Nested](Page.md#H1#H2) [Block](Page.md#^id)\n"
    )
    assert page.headings == ()
    assert page.links == (
        ParsedLink(1, "Page", "", False),
        ParsedLink(1, "Page", "", False),
        ParsedLink(1, "Page", "Section", False),
        ParsedLink(1, "", "Here", False),
        ParsedLink(2, "Page", "H2", False),
        ParsedLink(2, "Page", "", False),
        ParsedLink(2, "Draw.canvas", "", True),
        ParsedLink(3, "Sub/My Page.md", "Heading Text", False, markdown=True),
        ParsedLink(3, "a b.png", "", True, markdown=True),
        ParsedLink(5, "A#B.md", "H#X", False, markdown=True),
        ParsedLink(6, "Page.md", "H2", False, markdown=True),
        ParsedLink(6, "Page.md", "", False, markdown=True),
    )


def test_table_escaped_pipes_and_row_lines() -> None:
    page = parse_page(
        "| [[Title\\|Heading label]] | [Q](Q.md) |\n"
        "| --- | --- |\n"
        "| ![[Diagram.canvas\\|300]] | [[Title#Topic]] |\n"
        "| [[Body]] | x |\n"
    )
    assert page.links == (
        ParsedLink(1, "Title", "", False),
        ParsedLink(1, "Q.md", "", False, markdown=True),
        ParsedLink(3, "Diagram.canvas", "", True),
        ParsedLink(3, "Title", "Topic", False),
        ParsedLink(4, "Body", "", False),
    )


def test_comments_hide_contents_and_keep_code_and_original_line_numbers() -> None:
    page = parse_page(
        "## `literal %% words %%`\n"
        "%% Begins [[Ghost]]\n# Also hidden\nends %%\n"
        "%% Begin Waypoint %%\n- [[Kept]]\n%% End Waypoint %%\n"
        "```\n%% [[In code]]\n```\n"
        "inline `[[In span]]` $[[In math]]$ $$[[In display math]]$$ %%[[Hidden]]%%\n"
        "%% comment %%[[At line start]]\n"
        "next [multiline\nlabel](Next.md)\n"
        "\n    %% [[Indented code]]\n\n[[Last]]\n"
    )
    assert page.headings == (ParsedHeading(1, 2, "literal %% words %%", 1),)
    assert page.links == (
        ParsedLink(6, "Kept", "", False),
        ParsedLink(12, "At line start", "", False),
        ParsedLink(13, "Next.md", "", False, markdown=True),
        ParsedLink(18, "Last", "", False),
    )


def test_heading_key_normalizes_vietnamese_and_punctuation() -> None:
    assert heading_key("  A\u0302N #|^:%[]\\\tĐỜI  ") == "ân đời"


@pytest.mark.parametrize("line_break", ["\n", "  \n", "\\\n"])
def test_multiline_setext_heading_keeps_a_space_at_the_break(line_break: str) -> None:
    page = parse_page(f"Line one{line_break}Line two\n===\n")
    assert page.headings == (ParsedHeading(1, 1, "Line one Line two", 1),)


def test_dollar_amounts_do_not_hide_a_link() -> None:
    page = parse_page("Giá $5 và [[Thanh Nham]] $10. Công thức $[[In math]]$\n")
    assert page.links == (ParsedLink(1, "Thanh Nham", "", False),)


@pytest.mark.parametrize("opener", [" ", "\n"])
def test_unclosed_comment_hides_the_rest_of_the_page(opener: str) -> None:
    page = parse_page(f"[[Kept]]{opener}%% open\n[[Hidden]]\n\n# Hidden\n")
    assert page.links == (ParsedLink(1, "Kept", "", False),)
    assert page.headings == ()


def test_highlight_marks_are_not_in_a_heading_or_its_key() -> None:
    page = parse_page("## ==Linh== văn ==[[Map|bản đồ]]==\n\nText ==\n==\n")
    assert page.headings == (
        ParsedHeading(1, 2, "Linh văn bản đồ", 1),
        ParsedHeading(2, 1, "Text ==", 3),
    )
    assert heading_key(page.headings[0].text) == "linh văn bản đồ"
    assert page.links == (ParsedLink(1, "Map", "", False),)


def test_links_after_a_task_marker_keep_their_line() -> None:
    page = parse_page(
        "- [ ] [[A]] then\n  [[B]]\n- [x] ==[[C]]==\n  1. [X] [d](D.md)\n     [[E]]\n"
    )
    assert page.links == (
        ParsedLink(1, "A", "", False),
        ParsedLink(2, "B", "", False),
        ParsedLink(3, "C", "", False),
        ParsedLink(4, "D.md", "", False, markdown=True),
        ParsedLink(5, "E", "", False),
    )


def test_links_in_footnotes_follow_the_text_and_keep_the_line_they_are_written_on() -> None:
    page = parse_page(
        "[[Before]] one[^1] two^[inline [[In]]\n"
        "and [m](Mark.md) ^[deep\n[[Deep]]]] three\n"
        "[[After]]\n"
        "\n"
        "[^1]: [[Defined]]\n"
        "    lazy [[Second]]\n"
        "\n"
        "    - [[Item]]\n"
        "\n"
        "[^unused]: [[Ghost]] ^[[[Ghost inline]]]\n"
        "\n"
        "`[^1] [[Code]]` [[Last]]\n"
    )
    assert page.links == (
        ParsedLink(1, "Before", "", False),
        ParsedLink(4, "After", "", False),
        ParsedLink(13, "Last", "", False),
        ParsedLink(6, "Defined", "", False),
        ParsedLink(7, "Second", "", False),
        ParsedLink(9, "Item", "", False),
        ParsedLink(1, "In", "", False),
        ParsedLink(2, "Mark.md", "", False, markdown=True),
        ParsedLink(3, "Deep", "", False),
    )


def test_a_reference_in_the_text_of_a_link_leaves_it_a_link() -> None:
    page = parse_page(
        "Đầu\n[Tên[^1]](Page.md) [[Page|Tên]][^1]\n![Tên[^1]](a.png)\n\n[^1]: Note [[In note]]\n"
    )
    assert page.links == (
        ParsedLink(2, "Page.md", "", False, markdown=True),
        ParsedLink(2, "Page", "", False),
        ParsedLink(3, "a.png", "", True, markdown=True),
        ParsedLink(5, "In note", "", False),
    )


def test_two_definitions_of_one_label_keep_the_links_of_both() -> None:
    page = parse_page("a[^1]\n\n[^1]: One [[A]]\n\nb[^1]\n\n[^1]: Two\n    [[B]]\n")
    assert page.links == (ParsedLink(3, "A", "", False), ParsedLink(8, "B", "", False))


def test_an_inline_footnote_in_a_table_keeps_the_line_of_its_row() -> None:
    page = parse_page("| A |\n| - |\n| x |\n| y^[[[Row]]] |\n")
    assert page.links == (ParsedLink(4, "Row", "", False),)


def test_headings_in_a_definition_come_after_those_of_the_text() -> None:
    page = parse_page("# One[^1]\n\n[^1]: Note\n\n    ## In the note\n\n[^2]: # Unused\n\n# Two\n")
    assert page.headings == (
        ParsedHeading(1, 1, "One", 1),
        ParsedHeading(2, 1, "Two", 9),
        ParsedHeading(3, 2, "In the note", 5),
    )


def test_fence_inside_a_comment_cannot_hide_later_code_boundaries() -> None:
    page = parse_page(
        "%%\n```\n%%\n# `keep %% literal %%`\n~~~\n%% [[Code]]\n~~~\n%% hide %% [[Visible]]\n"
    )
    assert page.headings == (ParsedHeading(1, 1, "keep %% literal %%", 4),)
    assert page.links == (ParsedLink(8, "Visible", "", False),)
