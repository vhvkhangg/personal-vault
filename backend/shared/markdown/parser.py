"""Extract headings and internal links from Obsidian Markdown tokens."""

import re
from bisect import bisect_left
from dataclasses import dataclass
from unicodedata import normalize
from urllib.parse import unquote, urlsplit

from markdown_it import MarkdownIt
from markdown_it.token import Token
from mdit_py_plugins.dollarmath import dollarmath_plugin
from mdit_py_plugins.front_matter import front_matter_plugin

from shared.markdown.comments import strip_comments
from shared.markdown.frontmatter import YamlValue, read_frontmatter
from shared.markdown.wikilinks import wikilinks_plugin

_MARKDOWN = (
    MarkdownIt("commonmark", {"html": True})
    .enable(["table", "strikethrough"])
    .use(front_matter_plugin)
    .use(dollarmath_plugin, double_inline=True, allow_space=False, allow_digits=False)
    .use(wikilinks_plugin)
)
_MARKDOWN.core.ruler.before("block", "obsidian_comments", strip_comments)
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


def _links(inline: Token, base_line: int) -> list[ParsedLink]:
    breaks = [match.start() for match in re.finditer("\n", inline.content)]
    links = []
    for token in inline.children or ():
        if "offset" not in token.meta:
            continue
        line = base_line + bisect_left(breaks, token.meta["offset"])
        if token.type == "wikilink":
            links.append(
                ParsedLink(line, token.meta["target"], token.meta["heading"], token.meta["embed"])
            )
        else:
            address = token.attrGet("src" if token.type == "image" else "href")
            if isinstance(address, str) and (
                link := _markdown_link(address, line, embed=token.type == "image")
            ):
                links.append(link)
    return links


def parse_page(text: str) -> ParsedPage:
    tokens = _MARKDOWN.parse(normalize("NFC", text.removeprefix("\ufeff")))
    frontmatter: dict[str, YamlValue] = {}
    problems: tuple[str, ...] = ()
    headings: list[ParsedHeading] = []
    links: list[ParsedLink] = []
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
        elif token.type == "inline":
            links.extend(_links(token, line))
    return ParsedPage(frontmatter, tuple(headings), tuple(links), problems)
