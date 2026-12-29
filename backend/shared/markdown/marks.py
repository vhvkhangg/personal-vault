"""Read Obsidian's ==highlights==, paired like markdown-it's strikethrough."""

from collections.abc import Iterator
from itertools import accumulate

from markdown_it import MarkdownIt
from markdown_it.common.utils import isWhiteSpace
from markdown_it.rules_inline import StateInline
from markdown_it.rules_inline.state_inline import Delimiter
from markdown_it.token import Token

_MARKER = ord("=")


# Pattern: Plugin — delimiters go through markdown-it's own pairing, so nesting stays right.
def _tokenize(state: StateInline, silent: bool) -> bool:
    if silent or state.src[state.pos] != "=":
        return False
    start = end = state.pos
    while end < state.posMax and state.src[end] == "=":
        end += 1
    length = end - start
    if length < 2:
        return False
    # Only a space just inside stops a highlight. `scanDelims` also weighs punctuation, which
    # fails in Chinese: no space stands between a quoted word and its neighbours.
    can_open = end < state.posMax and not isWhiteSpace(ord(state.src[end]))
    can_close = start > 0 and not isWhiteSpace(ord(state.src[start - 1]))
    # The odd sign of a run stays outside the highlight.
    if length % 2 and not can_close:
        state.push("text", "", 0).content = "="
    for _ in range(length // 2):
        state.push("text", "", 0).content = "=="
        state.delimiters.append(
            Delimiter(
                marker=_MARKER,
                length=0,
                token=len(state.tokens) - 1,
                end=-1,
                open=can_open,
                close=can_close,
            )
        )
    if length % 2 and can_close:
        state.push("text", "", 0).content = "="
    state.pos = end
    return True


def _delimiter_lists(state: StateInline) -> Iterator[list[Delimiter]]:
    yield state.delimiters
    for meta in state.tokens_meta:
        if meta and "delimiters" in meta:
            yield meta["delimiters"]


def _lines(state: StateInline) -> list[int]:
    """The line, within this text, each token stands on."""
    breaks = (int(token.type in {"softbreak", "hardbreak"}) for token in state.tokens)
    return list(accumulate(breaks))


def _keep_to_a_line(state: StateInline) -> None:
    """Let a delimiter close only what its own line opened, so it can still open the next one."""
    lines = _lines(state)
    for delimiters in _delimiter_lists(state):
        line = opened = 0
        for delimiter in delimiters:
            if delimiter.marker != _MARKER:
                continue
            if lines[delimiter.token] != line:
                line, opened = lines[delimiter.token], 0
            delimiter.close = delimiter.close and opened > 0
            if delimiter.close:
                opened -= 1
            elif delimiter.open:
                opened += 1


def _mark_pairs(state: StateInline) -> None:
    lines = _lines(state)
    for delimiters in _delimiter_lists(state):
        for opener in delimiters:
            if opener.marker != _MARKER or opener.end < 0:
                continue
            closer = delimiters[opener.end]
            # Emphasis can hide the opener of this line, leaving one of an earlier line.
            if lines[opener.token] != lines[closer.token]:
                continue
            state.tokens[opener.token] = Token("mark_open", "mark", 1, markup="==")
            state.tokens[closer.token] = Token("mark_close", "mark", -1, markup="==")


def marks_plugin(md: MarkdownIt) -> None:
    md.inline.ruler.before("emphasis", "mark", _tokenize)
    md.inline.ruler2.before("balance_pairs", "mark_lines", _keep_to_a_line)
    md.inline.ruler2.after("balance_pairs", "mark", _mark_pairs)
