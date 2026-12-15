"""Remove Obsidian comments without moving the source's line numbers."""

import re
from bisect import bisect_left
from collections import defaultdict

from markdown_it.rules_core import StateCore
from markdown_it.token import Token

_MARKER = re.compile(r"%%|\\[\\`]|`+")
_BACKTICKS = re.compile(r"`+")


# Pattern: Plugin — comments may contain whole blocks, so strip them before block parsing.
def strip_comments(state: StateCore) -> None:
    text = state.src
    sections: list[str] = []
    while "%%" in text:
        cleaned, text = _strip_section(state, text)
        sections.append(cleaned)
    state.src = "".join(sections) + text


def _strip_section(state: StateCore, text: str) -> tuple[str, str]:
    # Probe the block structure so CommonMark, including containers, decides what is code.
    blocks: list[Token] = []
    state.md.block.parse(text, state.md, {}, blocks)
    line_starts = [0, *(match.end() for match in re.finditer("\n", text)), len(text)]
    code = _spans(blocks, line_starts, {"fence", "code_block"})
    inlines = _spans(blocks, line_starts, {"inline"})
    backticks: dict[int, list[int]] = defaultdict(list)
    for run in _BACKTICKS.finditer(text):
        backticks[len(run[0])].append(run.start())

    pieces: list[str] = []
    cursor = kept_from = code_index = inline_index = 0
    while marker := _MARKER.search(text, cursor):
        start, cursor = marker.span()
        while code_index < len(code) and code[code_index][1] <= start:
            code_index += 1
        if code_index < len(code) and code[code_index][0] <= start:
            cursor = code[code_index][1]
            continue
        if marker[0] == "%%":
            end = text.find("%%", cursor)
            if end < 0:
                pieces.extend((text[kept_from:start], "\n" * text.count("\n", start)))
                return "".join(pieces), ""
            pieces.extend((text[kept_from:start], "\n" * text.count("\n", start, end)))
            kept_from = cursor = end + 2
            while code_index < len(code) and code[code_index][0] < cursor:
                if cursor < code[code_index][1]:
                    # A delimiter inside the removed comment made the probe classify
                    # live text as code. Reprobe the unscanned suffix without it.
                    return "".join(pieces), text[cursor:]
                code_index += 1
        elif marker[0].startswith("`"):
            while inline_index < len(inlines) and inlines[inline_index][1] <= start:
                inline_index += 1
            if inline_index < len(inlines) and inlines[inline_index][0] <= start:
                positions = backticks[len(marker[0])]
                next_run = bisect_left(positions, cursor)
                if next_run < len(positions) and positions[next_run] < inlines[inline_index][1]:
                    cursor = positions[next_run] + len(marker[0])
    pieces.append(text[kept_from:])
    return "".join(pieces), ""


def _spans(tokens: list[Token], line_starts: list[int], kinds: set[str]) -> list[tuple[int, int]]:
    return [
        (line_starts[token.map[0]], line_starts[token.map[1]])
        for token in tokens
        if token.type in kinds and token.map
    ]
