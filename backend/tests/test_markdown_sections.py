from shared.markdown import parse_page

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
    from shared.markdown import page_sections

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
        'name: Fi el\ntags: đá, gió\nempty:\nmap: {"shape": ["round", null]}\n\nDấu â.'
    )
    assert sections[1].text == (
        "alias Map > North North Map\ncaption alt with x, y, bold\nline two.\n\n"
        "- one\n- two\n- nested\n\nA | B\nc | d\n\n"
        "Title\nBody\ncontinued\n\nSecond paragraph\n\n"
        "<a> raw\n  indent\n\na+b\n\nHTML text"
    )
    assert [section.text for section in sections[2:]] == ["South", "West"]


def test_empty_intro_and_heading_are_kept_and_inline_heading_is_plain() -> None:
    from shared.markdown import Section, page_sections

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


def test_only_the_first_paragraph_of_a_quote_can_open_a_callout() -> None:
    from shared.markdown import page_sections

    [section] = page_sections("> [!note]- Heading\n> Body\n>\n> [!note] Ordinary text")
    assert section.text == "Heading\nBody\n\n[!note] Ordinary text"
    [escaped] = page_sections(r"> \[!note] Literal marker")
    assert escaped.text == "[!note] Literal marker"
