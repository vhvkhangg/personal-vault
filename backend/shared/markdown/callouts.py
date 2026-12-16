"""Turn marked blockquotes into Obsidian callouts at render time."""

import re
from dataclasses import replace

from markdown_it.token import Token

from shared.markdown.sanitize import CALLOUT_TYPE

_MARKER = re.compile(r"^\[!([^\]\n]*)\]([+-]?)[ \t]*")


def _html(content: str) -> Token:
    return Token("html_block", "", 0, content=content)


def _title_body(inline: Token, end: int, kind: str) -> tuple[Token, Token]:
    title: list[Token] = []
    body: list[Token] = []
    on_title = True
    for child in inline.children or ():
        if not on_title:
            body.append(child)
        elif child.type in {"softbreak", "hardbreak"}:
            on_title = False
        elif end:
            # An invalid type can itself contain Markdown formatting characters.
            if child.type == "text":
                if len(child.content) > end:
                    title.append(replace(child, content=child.content[end:]))
                end = max(0, end - len(child.content))
            else:
                end = max(0, end - len(child.markup))
        else:
            title.append(child)
    return (
        replace(inline, children=title or [Token("text", "", 0, content=kind.capitalize())]),
        replace(inline, children=body),
    )


def transform(tokens: list[Token]) -> list[Token]:
    result: list[Token] = []
    quotes: list[str | None] = []
    remaining = iter(enumerate(tokens))
    for index, token in remaining:
        if token.type == "blockquote_close":
            tag = quotes.pop()
            result.append(_html(f"</div></{tag}>\n") if tag else token)
            continue
        if token.type != "blockquote_open":
            result.append(token)
            continue
        paragraph = tokens[index + 1]
        inline = tokens[index + 2] if paragraph.type == "paragraph_open" else None
        marker = _MARKER.match(inline.content) if inline is not None else None
        if inline is None or marker is None:
            quotes.append(None)
            result.append(token)
            continue
        if inline.children and inline.children[0].type == "text":
            # Count unescaped characters when the whole marker is in one text token.
            marker = _MARKER.match(inline.children[0].content) or marker
        kind, fold = marker.groups()
        kind = kind.lower()
        if not CALLOUT_TYPE.fullmatch(kind):
            kind = "note"
        tag, title_tag = ("details", "summary") if fold else ("div", "div")
        opened = " open" if fold == "+" else ""
        quotes.append(tag)
        title, body = _title_body(inline, marker.end(), kind)
        result.extend(
            (
                _html(f'<{tag} class="callout" data-callout="{kind}"{opened}>'),
                _html(f'<{title_tag} class="callout-title">'),
                title,
                _html(f'</{title_tag}><div class="callout-content">'),
            )
        )
        next(remaining)  # paragraph open
        next(remaining)  # inline
        _, closing = next(remaining)
        if body.children:
            result.extend((paragraph, body, closing))
    return result
