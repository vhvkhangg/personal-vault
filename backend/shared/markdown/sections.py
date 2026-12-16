"""Extract plain sections with the same heading anchors as the Reader."""

import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from unicodedata import normalize

from markdown_it.token import Token

from shared.markdown.frontmatter import frontmatter_text, read_frontmatter
from shared.markdown.parser import MARKDOWN
from shared.markdown.render import link_text
from shared.text import html_to_text

_CALLOUT = re.compile(r"^\[![^\]\n]*\][+-]?[ \t]*")
_LITERAL = {"text", "code_inline", "math_inline", "math_inline_double"}
_BLOCK = {"code_block", "fence", "math_block", "math_block_label"}


@dataclass(frozen=True)
class Section:
    heading: int | None
    path: tuple[str, ...]
    text: str


def _inline(children: Sequence[Token]) -> str:
    parts: list[str] = []
    for child in children:
        if child.type in _LITERAL:
            parts.append(child.content)
        elif child.type in {"softbreak", "hardbreak"}:
            parts.append("\n")
        elif child.type == "wikilink":
            parts.append(
                link_text(child.meta["target"], child.meta["heading"], child.meta["alias"])
            )
        elif child.type == "image":
            parts.append(_inline(child.children or ()))
    return "".join(parts)


@dataclass
class _Blocks:
    paragraphs: list[str] = field(default_factory=list)
    list_items: list[list[str]] = field(default_factory=list)
    active_items: list[list[str] | None] = field(default_factory=list)
    table_rows: list[str] = field(default_factory=list)
    cells: list[str] | None = None

    def add(self, text: str) -> None:
        if self.cells is not None:
            self.cells.append(" ".join(text.split()))
        elif self.active_items:
            item = self.active_items[-1]
            if item is None:
                item = []
                self.active_items[-1] = item
                self.list_items.append(item)
            item.append(" ".join(text.split()))
        else:
            self.paragraphs.append(text)

    def close_list(self) -> None:
        if self.list_items:
            items = "\n".join("- " + " ".join(filter(None, item)) for item in self.list_items)
            self.paragraphs.append(items)
            self.list_items.clear()

    def finish(self) -> str:
        self.close_list()
        joined = "\n\n".join(
            "\n".join(line.rstrip() for line in paragraph.splitlines()).strip("\n")
            for paragraph in self.paragraphs
            if paragraph.strip()
        )
        return normalize("NFC", re.sub(r"\n{3,}", "\n\n", joined))


def page_sections(text: str) -> tuple[Section, ...]:
    tokens = MARKDOWN.parse(normalize("NFC", text.removeprefix("\ufeff")))
    sections: list[Section] = []
    path: list[tuple[int, str]] = []
    heading: int | None = None
    blocks = _Blocks()
    skip_inline = -1
    for index, token in enumerate(tokens):
        kind = token.type
        if kind == "heading_open":
            sections.append(Section(heading, tuple(label for _, label in path), blocks.finish()))
            heading = len(sections)
            level = int(token.tag[1:])
            while path and path[-1][0] >= level:
                path.pop()
            path.append((level, " ".join(_inline(tokens[index + 1].children or ()).split())))
            blocks = _Blocks(active_items=[None] * len(blocks.active_items))
            skip_inline = index + 1
        elif kind == "front_matter" and token.map is not None:
            values, _ = read_frontmatter(token.content, token.map[0] + 2)
            blocks.add(frontmatter_text(values, empty_null=True))
        elif kind == "inline" and index != skip_inline:
            plain = _inline(token.children or ())
            if (
                index >= 2
                and tokens[index - 2].type == "blockquote_open"
                and _CALLOUT.match(token.content)
            ):
                plain = _CALLOUT.sub("", plain, count=1)
            blocks.add(plain)
        elif kind == "list_item_open":
            item: list[str] = []
            blocks.active_items.append(item)
            blocks.list_items.append(item)
        elif kind == "list_item_close":
            blocks.active_items.pop()
        elif kind in {"bullet_list_close", "ordered_list_close"} and not blocks.active_items:
            blocks.close_list()
        elif kind == "tr_open":
            blocks.cells = []
        elif kind == "tr_close" and blocks.cells is not None:
            blocks.table_rows.append(" | ".join(blocks.cells))
            blocks.cells = None
        elif kind == "table_close":
            blocks.add("\n".join(blocks.table_rows))
            blocks.table_rows.clear()
        elif kind in _BLOCK:
            blocks.add(token.content)
        elif kind == "html_block":
            blocks.add(html_to_text(token.content))
    sections.append(Section(heading, tuple(label for _, label in path), blocks.finish()))
    return tuple(sections)
