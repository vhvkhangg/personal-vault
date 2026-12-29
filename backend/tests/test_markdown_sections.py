from unicodedata import normalize

from shared.markdown import Section, page_sections, parse_page

TEXT = """---
name: Fi el
tags: [đá, gió]
empty: null
map: {shape: [round, null]}
---

Dấu â. %% invisible %%

## Năng lực
[[Map#North|alias]] [[Map#North]] [[#North]] [[Map]]
[caption](Map.md) ![alt](remote.jpg) with `x`, $y$, <b>bold</b>\\
line two.

1. one
2. two
   - nested

| A | B |
| - | - |
| c | d |

> [!tip]+ **Title**
> Body
> continued
>
> Second paragraph

```text
<a> raw
  indent
```

$$
a+b
$$

<div>HTML <b>text</b></div>

---

### Hướng
South

## Khác
West
"""


def test_sections_keep_reader_heading_numbers_plain_blocks_and_paths() -> None:
    sections = page_sections(TEXT)
    assert [section.heading for section in sections] == [
        None,
        *(heading.order for heading in parse_page(TEXT).headings),
    ]
    assert [section.path for section in sections] == [
        (),
        ("Năng lực",),
        ("Năng lực", "Hướng"),
        ("Khác",),
    ]
    assert sections[0].text == (
        'name: Fi el\ntags: đá, gió\nempty:\nmap: {"shape": ["round", ""]}\n\nDấu â.'
    )
    assert sections[1].text == (
        "alias Map > North North Map\ncaption alt with x, y, bold\nline two.\n\n"
        "- one\n- two\n- nested\n\nA | B\nc | d\n\n"
        "Title\nBody\ncontinued\n\nSecond paragraph\n\n"
        "<a> raw\n  indent\n\na+b\n\nHTML text"
    )
    assert [section.text for section in sections[2:]] == ["South", "West"]


def test_empty_intro_and_heading_are_kept_and_inline_heading_is_plain() -> None:
    assert page_sections("# [[Note#Top|Alias]] $x$ ![flag](flag.png)\n## Next") == (
        Section(None, (), ""),
        Section(1, ("Alias x flag",), ""),
        Section(2, ("Alias x flag", "Next"), ""),
    )


def test_frontmatter_formatter_keeps_reader_display_for_nested_values() -> None:
    from shared.markdown.frontmatter import frontmatter_text

    assert frontmatter_text(parse_page(TEXT).frontmatter) == (
        'name: Fi el\ntags: đá, gió\nempty: null\nmap: {"shape": ["round", null]}'
    )


def test_plain_frontmatter_blanks_top_level_and_nested_nulls() -> None:
    from shared.markdown.frontmatter import frontmatter_plain

    assert frontmatter_plain(parse_page(TEXT).frontmatter) == (
        'name: Fi el\ntags: đá, gió\nempty: \nmap: {"shape": ["round", ""]}'
    )


def test_sections_normalize_heading_and_body_to_nfc() -> None:
    decomposed = normalize("NFD", "Linh văn")
    assert decomposed != "Linh văn"
    _, section = page_sections(f"# {decomposed}\n{decomposed}")
    assert section == Section(1, ("Linh văn",), "Linh văn")


def test_sections_collapse_three_blank_lines_and_remove_trailing_spaces() -> None:
    [section] = page_sections("first  \n\n\n\nsecond  \n")
    assert section.text == "first\n\nsecond"


def test_highlights_and_tasks_read_as_text() -> None:
    [section] = page_sections("A ==**bright** [[Map]]== day\n\n- [ ] buy\n- [x] ==sell==\n")
    assert section.text == "A bright Map day\n\n- ☐ buy\n- ☑ sell"


def test_footnotes_are_read_at_the_end_of_the_last_section() -> None:
    sections = page_sections(
        "# One\nFirst[^1] text^[inline ==note==].\n\n"
        "[^1]: Defined [[Map]]\n\n    - [ ] item\n\n[^2]: Unused\n\n# Two\nLast.\n"
    )
    assert sections == (
        Section(None, (), ""),
        Section(1, ("One",), "First text."),
        Section(2, ("Two",), "Last.\n\nDefined Map\n\n- ☐ item\n\ninline note"),
    )


def test_two_definitions_of_one_label_are_both_read() -> None:
    [section] = page_sections("a[^1]\n\n[^1]: One\n\nb[^1]\n\n[^1]: Two\n")
    assert section.text == "a\n\nb\n\nOne\n\nTwo"


def test_a_heading_in_a_footnote_keeps_its_number() -> None:
    text = "# One[^1]\n\n[^1]: Note\n\n    ## In the note\n\n    Under\n\n# Two\nLast.\n"
    sections = page_sections(text)
    assert [section.heading for section in sections] == [None, 1, 2, 3]
    assert sections[2] == Section(2, ("Two",), "Last.\n\nNote")
    assert sections[3] == Section(3, ("Two", "In the note"), "Under")


def test_only_the_first_paragraph_of_a_quote_can_open_a_callout() -> None:
    [section] = page_sections("> [!note]- Heading\n> Body\n>\n> [!note] Ordinary text")
    assert section.text == "Heading\nBody\n\n[!note] Ordinary text"
    [escaped] = page_sections(r"> \[!note] Literal marker")
    assert escaped.text == "[!note] Literal marker"
