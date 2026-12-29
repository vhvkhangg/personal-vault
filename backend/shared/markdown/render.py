"""Render indexed Obsidian Markdown into sanitised, linkable HTML."""

import re
from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from enum import StrEnum
from html import escape
from itertools import dropwhile
from typing import override
from unicodedata import normalize
from urllib.parse import urlsplit

from markdown_it import MarkdownIt
from markdown_it.renderer import RendererHTML
from markdown_it.token import Token
from markdown_it.utils import EnvType, OptionsDict

from shared.markdown.callouts import transform
from shared.markdown.parser import (
    MARKDOWN,
    ParsedLink,
    configure_markdown,
    link_tokens,
    picture_code,
)
from shared.markdown.sanitize import FENCE_LANGUAGE, WEB_SCHEMES, sanitize_html


class LinkState(StrEnum):
    RESOLVED = "resolved"
    MISSING_HEADING = "missing_heading"
    MISSING_PAGE = "missing_page"
    OTHER_FILE = "other_file"


@dataclass(frozen=True)
class RenderLink:
    state: LinkState
    page_id: str | None = None
    heading: int | None = None
    title: str | None = None  # stands in place of the typed target when the link has no alias


@dataclass(frozen=True)
class Picture:
    """A picture of the page itself; both addresses are the app's own."""

    small: str
    whole: str
    caption: str


@dataclass(frozen=True)
class RenderTexts:
    """The words around links and files. The defaults are the Reader's."""

    missing_page: str = "Không có trang này"
    missing_heading: str = "Trang có, heading không có"
    other_file: str = "Tệp không phải trang; mở trong Obsidian để xem."
    remote_image: str = "Ảnh ngoài vault, app không tải."
    missing_picture: str = "Ảnh này không còn."  # the Reader has no pictures of its own
    file_embed: str = "Tệp {name}: mở trong Obsidian để xem."
    embed_mark: str = ""  # after the link to an embedded page


READER_TEXTS = RenderTexts()


class _DisplayMarkdown(MarkdownIt):
    @override
    def validateLink(self, url: str) -> bool:
        # The display rules replace unsupported destinations with labels before sanitising.
        return True


_DISPLAY = configure_markdown(_DisplayMarkdown("commonmark", {"html": True}))
_BLOCKED_SCHEME = re.compile(r"\b(?:javascript|vbscript|file|data):", re.IGNORECASE)


def _file_embed(target: str, texts: RenderTexts) -> str:
    return f'<span class="file-embed">{escape(texts.file_embed.format(name=target))}</span>'


def _vault_link(
    link: RenderLink, page_id: str, texts: RenderTexts, *, embed: bool
) -> tuple[str, str]:
    if link.state == LinkState.MISSING_PAGE:
        return f'<span class="missing-link" title="{escape(texts.missing_page)}">', "</span>"
    if link.state == LinkState.OTHER_FILE:
        return f'<span class="file-link" title="{escape(texts.other_file)}">', "</span>"
    if link.page_id is None:
        raise ValueError("A link to an indexed page requires its id")
    href = link.page_id
    css = "internal-link embed-link" if embed else "internal-link"
    title = ""
    if link.state == LinkState.MISSING_HEADING:
        css += " missing-heading"
        title = f' title="{escape(texts.missing_heading)}"'
    elif link.heading is not None:
        href = f"{'' if href == page_id else href}#h-{link.heading}"
    mark = escape(texts.embed_mark) if embed else ""
    return f'<a href="{escape(href)}" class="{css}"{title}>', f"</a>{mark}"


def link_text(target: str, heading: str, alias: str) -> str:
    return alias or " > ".join(part for part in (target, heading) if part)


def _wiki(
    renderer: RendererHTML, tokens: Sequence[Token], idx: int, options: OptionsDict, env: EnvType
) -> str:
    token = tokens[idx]
    parsed, link = token.meta["render_link"]
    if parsed.embed and link.state == LinkState.OTHER_FILE:
        return _file_embed(parsed.target, env["texts"])
    text = link_text(link.title or parsed.target, parsed.heading, token.meta["alias"])
    opening, closing = _vault_link(link, env["page_id"], env["texts"], embed=parsed.embed)
    return f"{opening}{escape(text)}{closing}"


def _scheme(address: str) -> str:
    try:
        return urlsplit(address).scheme
    except ValueError:
        return ""


def _image(
    renderer: RendererHTML, tokens: Sequence[Token], idx: int, options: OptionsDict, env: EnvType
) -> str:
    token = tokens[idx]
    if indexed := token.meta.get("render_link"):
        return _file_embed(indexed[0].target, env["texts"])
    if env["pictures"] is not None:
        return _page_image(token, env["pictures"], env["texts"])
    alt = renderer.renderInlineAsText(token.children or [], options, env)
    title = escape(env["texts"].remote_image)
    return f'<span class="remote-image" title="{title}">{escape(alt)}</span>'


def _page_image(token: Token, pictures: Mapping[str, Picture], texts: RenderTexts) -> str:
    written = _plain_text(token.children)
    code = picture_code(token)
    picture = pictures.get(code) if code else None
    if picture is None:
        reason = texts.missing_picture if code else texts.remote_image
        label = escape(written or reason)
        return f'<span class="remote-image" title="{escape(reason)}">{label}</span>'
    caption = escape(written or picture.caption)
    image = f'<img src="{escape(picture.small)}" alt="{caption}" loading="lazy">'
    if not token.meta.get("in_link"):
        image = f'<a href="{escape(picture.whole)}" target="_blank">{image}</a>'
    under = f"<br>{caption}" if caption else ""
    return f'<span class="note-image">{image}{under}</span>'


def _plain_text(tokens: Sequence[Token] | None) -> str:
    """What the brackets of a picture say, without the marks around it."""
    parts = []
    for token in tokens or ():
        if token.type in {"softbreak", "hardbreak"}:
            parts.append(" ")
        else:
            parts.append(_plain_text(token.children) if token.children else token.content)
    return "".join(parts).strip()


def _literal(
    renderer: RendererHTML, tokens: Sequence[Token], idx: int, options: OptionsDict, env: EnvType
) -> str:
    token = tokens[idx]
    content = escape(token.content)
    if token.type == "math_inline":
        return f'<span class="math math-inline">{content}</span>'
    if token.type == "math_inline_double":
        return f'<span class="math math-block">{content.strip()}</span>'
    if token.type.startswith("math_"):
        return f'<div class="math math-block">{content.strip()}</div>\n'
    info = token.info.strip().lower().split(maxsplit=1)
    language = info[0] if info else ""
    if language == "mermaid":
        return f'<pre class="mermaid">{content}</pre>\n'
    css = f' class="language-{language}"' if FENCE_LANGUAGE.fullmatch(language) else ""
    return f"<pre><code{css}>{content}</code></pre>\n"


def _link_markup(token: Token, page_id: str, texts: RenderTexts) -> tuple[str, str]:
    if indexed := token.meta.get("render_link"):
        return _vault_link(indexed[1], page_id, texts, embed=False)
    address = str(token.attrGet("href") or "")
    if _scheme(address) in WEB_SCHEMES:
        return f'<a href="{escape(address)}" class="external-link" target="_blank">', "</a>"
    return "", ""


def _render_links(children: list[Token], page_id: str, texts: RenderTexts) -> None:
    closings: list[str] = []
    for child in children:
        if child.type == "link_open":
            opening, closing = _link_markup(child, page_id, texts)
            child.type, child.content = "html_inline", opening
            closings.append(closing)
        elif child.type == "link_close":
            child.type, child.content = "html_inline", closings.pop()
        elif child.type == "image" and closings and closings[-1].startswith("</a>"):
            child.meta["in_link"] = True  # HTML has no link inside a link: the written one stays


def _render_tokens(text: str) -> tuple[list[Token], list[tuple[Token, ParsedLink]]]:
    tokens = MARKDOWN.parse(text)
    indexed = list(link_tokens(tokens))
    if _BLOCKED_SCHEME.search(text):
        display = _DISPLAY.parse(text)
        display_links = list(link_tokens(display))
        # A rejected destination can contain text that the index recognised as a vault link.
        same_links = [link for _, link in display_links] == [link for _, link in indexed]
        same_headings = [t.map for t in display if t.type == "heading_open"] == [
            t.map for t in tokens if t.type == "heading_open"
        ]
        same_footnotes = _footnotes(display) == _footnotes(tokens)
        if same_links and same_headings and same_footnotes:
            return display, display_links
    return tokens, indexed


def _footnotes(tokens: list[Token]) -> list[tuple[str, list[int] | None, str]]:
    # They are the last tokens of a page.
    notes = dropwhile(lambda token: token.type != "footnote_block_open", tokens)
    return [(token.type, token.map, token.content) for token in notes]


def render_page(
    text: str,
    *,
    page_id: str,
    links: Sequence[RenderLink],
    texts: RenderTexts = READER_TEXTS,
    pictures: Mapping[str, Picture] | None = None,
) -> str:
    """`pictures`: the page's own by their code (`picture_code`); None: it can have none, and
    `anh:` is an address like any other."""
    tokens, indexed = _render_tokens(normalize("NFC", text.removeprefix("\ufeff")))
    if len(indexed) != len(links):
        raise ValueError(f"Expected {len(indexed)} indexed links, received {len(links)}")
    for (token, parsed), link in zip(indexed, links, strict=True):
        token.meta["render_link"] = (parsed, link)
    heading = 0
    for token in tokens:
        if token.type == "heading_open":
            heading += 1
            token.attrSet("id", f"h-{heading}")
        elif token.type == "inline" and token.children:
            _render_links(token.children, page_id, texts)
    display = transform([token for token in tokens if token.type != "front_matter"])
    env = {"page_id": page_id, "texts": texts, "pictures": pictures}
    html = MARKDOWN.renderer.render(display, MARKDOWN.options, env)
    if pictures is None:
        return sanitize_html(html).strip()
    own = pictures.values()
    addresses = frozenset(address for one in own for address in (one.small, one.whole))
    return sanitize_html(html, pictures=addresses).strip()


MARKDOWN.add_render_rule("wikilink", _wiki)
MARKDOWN.add_render_rule("image", _image)
for _rule in ("math_inline", "math_inline_double", "math_block", "math_block_label", "fence"):
    MARKDOWN.add_render_rule(_rule, _literal)
