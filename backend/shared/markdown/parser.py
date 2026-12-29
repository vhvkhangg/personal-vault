"""Extract headings and internal links from Obsidian Markdown tokens."""

import re
from bisect import bisect_left
from collections.abc import Iterator
from dataclasses import dataclass
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.dollarmath import dollarmath_plugin
from mdit_py_plugins.front_matter import front_matter_plugin

from shared.markdown.comments import strip_comments
from shared.markdown.footnotes import footnotes_plugin
from shared.markdown.frontmatter import YamlValue, read_frontmatter
from shared.markdown.marks import marks_plugin
from shared.markdown.tasks import tasks_plugin
from shared.markdown.wikilinks import wikilinks_plugin


def configure_markdown(md: MarkdownIt) -> MarkdownIt:
    md.enable(["table", "strikethrough"])
    md.use(front_matter_plugin)
    md.use(dollarmath_plugin, double_inline=True, allow_space=False, allow_digits=False)
    md.use(wikilinks_plugin)
    md.use(marks_plugin)
    md.use(footnotes_plugin)
    # Used last, so it runs first: a moved definition cannot make a later paragraph an item's first.
    md.use(tasks_plugin)
    md.core.ruler.before("block", "obsidian_comments", strip_comments)
    return md


MARKDOWN = configure_markdown(MarkdownIt("commonmark", {"html": True}))
_PICTURE_ADDRESS = re.compile(r"anh:([0-9a-fA-F]{12})")
_HEADING_PUNCTUATION = str.maketrans(dict.fromkeys("#|^:%[]\\", " "))


@dataclass(frozen=True)
class ParsedHeading:
    order: int
    level: int
    text: str
    line: int


@dataclass(frozen=True)
class ParsedLink:
    line: int
    target: str
    heading: str
    embed: bool
    markdown: bool = False


@dataclass(frozen=True)
class ParsedPage:
    frontmatter: dict[str, YamlValue]
    headings: tuple[ParsedHeading, ...]
    links: tuple[ParsedLink, ...]
    problems: tuple[str, ...]


def heading_key(text: str) -> str:
    return " ".join(normalize("NFC", text).casefold().translate(_HEADING_PUNCTUATION).split())


def _markdown_link(address: str, line: int, *, embed: bool) -> ParsedLink | None:
    try:
        parts = urlsplit(address)
    except ValueError:
        return None
    if parts.scheme:
        return None
    target, _, fragment = address.partition("#")
    heading = unquote(fragment.rsplit("#", 1)[-1])
    if heading.startswith("^"):
        heading = ""
    return ParsedLink(line, unquote(target), heading, embed, markdown=True)


def link_tokens(tokens: list[Token]) -> Iterator[tuple[Token, ParsedLink]]:
    for inline in tokens:
        if inline.type != "inline" or inline.map is None:
            continue
        breaks = [match.start() for match in re.finditer("\n", inline.content)]
        for token in inline.children or ():
            if "offset" not in token.meta:
                continue
            line = inline.map[0] + 1 + bisect_left(breaks, token.meta["offset"])
            if token.type == "wikilink":
                yield (
                    token,
                    ParsedLink(
                        line, token.meta["target"], token.meta["heading"], token.meta["embed"]
                    ),
                )
            else:
                address = token.attrGet("src" if token.type == "image" else "href")
                if isinstance(address, str) and (
                    link := _markdown_link(address, line, embed=token.type == "image")
                ):
                    yield token, link


def picture_code(image: Token) -> str | None:
    """The code of a picture of the page itself, `![…](anh:<code>)`; None for another address."""
    found = _PICTURE_ADDRESS.fullmatch(str(image.attrGet("src") or ""))
    return found[1].lower() if found else None


def picture_codes(text: str) -> set[str]:
    """The codes of the pictures that stand in a text; one inside code or a comment does not."""
    return {
        code
        for inline in _parse(text)
        for token in inline.children or ()
        if token.type == "image" and (code := picture_code(token))
    }


def _parse(text: str) -> list[Token]:
    return MARKDOWN.parse(normalize("NFC", text.removeprefix("\ufeff")))


def parse_page(text: str) -> ParsedPage:
    tokens = _parse(text)
    frontmatter: dict[str, YamlValue] = {}
    problems: tuple[str, ...] = ()
    headings: list[ParsedHeading] = []
    for index, token in enumerate(tokens):
        if token.map is None:
            continue
        line = token.map[0] + 1
        if token.type == "front_matter":
            frontmatter, problems = read_frontmatter(token.content, line + 1)
        elif token.type == "heading_open":
            plain = "".join(
                " " if child.type in {"softbreak", "hardbreak"} else child.content
                for child in tokens[index + 1].children or ()
                if child.type in {"text", "code_inline", "wikilink", "softbreak", "hardbreak"}
            )
            headings.append(ParsedHeading(len(headings) + 1, int(token.tag[1:]), plain, line))
    return ParsedPage(
        frontmatter, tuple(headings), tuple(link for _, link in link_tokens(tokens)), problems
    )
