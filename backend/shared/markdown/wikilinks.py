"""Read Obsidian's wikilinks and keep offsets for link source lines."""

import re
from collections.abc import Callable

from markdown_it import MarkdownIt
from markdown_it.rules_inline import StateInline, image, link

_WIKILINK = re.compile(r"(!?)\[\[([^\n\[]+?)\]\]")
type InlineRule = Callable[[StateInline, bool], bool]


# Pattern: Plugin — produce an atomic token before CommonMark tries a link or image.
def _wikilink(state: StateInline, silent: bool) -> bool:
    match = _WIKILINK.match(state.src, state.pos, state.posMax)
    if match is None:
        return False
    embed, body = match.groups()
    destination, _, alias = body.replace(r"\|", "|").partition("|")
    target, _, fragments = destination.strip().partition("#")
    heading = fragments.rsplit("#", 1)[-1].strip()
    if heading.startswith("^"):
        heading = ""
    if not silent:
        token = state.push("wikilink", "", 0)
        token.content = alias.strip() or target.strip() or heading
        token.meta.update(
            target=target.strip(),
            heading=heading,
            alias=alias.strip(),
            embed=bool(embed),
            offset=state.pos,
        )
    state.pos = match.end()
    return True


def _with_offset(rule: InlineRule, token_type: str) -> InlineRule:
    def parse(state: StateInline, silent: bool) -> bool:
        offset, start = state.pos, len(state.tokens)
        if not rule(state, silent):
            return False
        if not silent:
            token = next(token for token in state.tokens[start:] if token.type == token_type)
            token.meta["offset"] = offset
        return True

    return parse


def wikilinks_plugin(md: MarkdownIt) -> None:
    md.inline.ruler.before("link", "wikilink", _wikilink)
    md.inline.ruler.at("link", _with_offset(link, "link_open"))
    md.inline.ruler.at("image", _with_offset(image, "image"))
