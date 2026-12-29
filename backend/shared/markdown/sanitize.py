"""HTML allow-list for the Reader's Markdown and raw HTML."""

import re
from functools import partial

import nh3

_HEADINGS = {f"h{level}" for level in range(1, 7)}
_TAGS = _HEADINGS | {
    "a",
    "b",
    "blockquote",
    "br",
    "code",
    "del",
    "details",
    "div",
    "em",
    "hr",
    "i",
    "kbd",
    "li",
    "mark",
    "ol",
    "p",
    "pre",
    "s",
    "section",
    "span",
    "strong",
    "sub",
    "summary",
    "sup",
    "table",
    "tbody",
    "td",
    "th",
    "thead",
    "tr",
    "u",
    "ul",
}
_ATTRIBUTES = {
    **{key: {"id"} for key in _HEADINGS},
    **{
        key: {"class", "style", "title"}
        for key in ["div", "span", "b", "i", "p", "pre", "code", "td", "th", "summary"]
    },
    "a": {"href", "title", "target", "class", "id"},
    "div": {"class", "style", "title", "data-callout"},
    "details": {"class", "data-callout", "open"},
    "ol": {"start", "class"},
    "section": {"class"},
    "sup": {"class"},
    "li": {"class", "id"},
}
_CLASSES = {
    "internal-link",
    "missing-heading",
    "missing-link",
    "file-link",
    "embed-link",
    "file-embed",
    "remote-image",
    "note-image",
    "external-link",
    "math",
    "math-inline",
    "math-block",
    "mermaid",
    "callout",
    "callout-title",
    "callout-content",
}
_CLASSES_BY_TAG = {
    "section": {"footnotes"},
    "ol": {"footnotes-list"},
    "li": {"footnote-item"},
    "sup": {"footnote-ref"},
    "a": _CLASSES | {"footnote-backref"},
}
_HEADING_ID = re.compile(r"h-[0-9]+")
_FOOTNOTE_ID = re.compile(r"fn[0-9]+|fnref[0-9]+(?::[0-9]+)?")
_STYLES = {
    "color",
    "background-color",
    "font-weight",
    "font-style",
    "text-decoration",
    "text-align",
    "letter-spacing",
    "text-shadow",
    "padding",
    "margin",
    "border",
    "border-radius",
    "display",
    "flex",
    "flex-direction",
    "flex-wrap",
    "gap",
    "justify-content",
    "align-items",
}
WEB_SCHEMES = {"http", "https", "mailto"}
CALLOUT_TYPE = re.compile(r"[a-z0-9-]{1,40}")
FENCE_LANGUAGE = re.compile(r"[a-z0-9_+-]+")
# Before a scheme a browser skips these characters only, no other Unicode space.
_WEB_ADDRESS = re.compile(r"[\x00-\x20]*(?:https?://|mailto:)", re.IGNORECASE)
# A browser reads `http:/x` and `http:x` on a page of the app as a path of the app.
_APP_PATH = re.compile(r"[/\\]|^[\x00-\x20]*https?:", re.IGNORECASE)
# nh3 escapes `"`, `<` and `>` inside the values it writes.
_IMG_WITHOUT_SRC = re.compile(r'<img(?: (?!src=)[a-z]+="[^"]*")*>')


def _filter_attribute(tag: str, attr: str, value: str) -> str | None:
    if attr == "class":
        return (
            " ".join(
                word
                for word in value.split()
                if word in _CLASSES_BY_TAG.get(tag, _CLASSES)
                or (
                    tag == "code"
                    and word.startswith("language-")
                    and FENCE_LANGUAGE.fullmatch(word[9:])
                )
            )
            or None
        )
    if attr == "id":
        allowed = _HEADING_ID if tag in _HEADINGS else _FOOTNOTE_ID
        return value if allowed.fullmatch(value) else None
    if attr == "data-callout" and not CALLOUT_TYPE.fullmatch(value):
        return None
    if attr == "target" and value != "_blank":
        return None
    if attr == "start" and not re.fullmatch(r"[0-9]+", value):
        return None
    return value


def _filter_with_pictures(
    tag: str, attr: str, value: str, *, pictures: frozenset[str]
) -> str | None:
    if tag == "img":
        plain = attr == "alt" or (attr, value) == ("loading", "lazy")
        return value if plain or (attr == "src" and value in pictures) else None
    if (tag, attr) == ("a", "href") and _is_app_path(value) and value not in pictures:
        return None
    return _filter_attribute(tag, attr, value)


def _is_app_path(address: str) -> bool:
    # A link to a note or a heading has no slash; a browser reads "\" as "/".
    return _WEB_ADDRESS.match(address) is None and _APP_PATH.search(address) is not None


def sanitize_html(html: str, *, pictures: frozenset[str] | None = None) -> str:
    """`pictures`: the only addresses an `img` may load, and the only paths of the app a link may
    open; it may be empty. None (the Reader): no `img`, and links as they are."""
    own = pictures is not None
    cleaned = nh3.clean(
        html,
        tags=_TAGS | {"img"} if own else _TAGS,
        attributes={**_ATTRIBUTES, "img": {"src", "alt", "loading"}} if own else _ATTRIBUTES,
        attribute_filter=(
            _filter_attribute
            if pictures is None
            else partial(_filter_with_pictures, pictures=pictures)
        ),
        filter_style_properties=_STYLES,
        url_schemes=WEB_SCHEMES,
        link_rel="noopener noreferrer",
        strip_comments=True,
    )
    # nh3 drops a refused address and leaves its empty `img` behind.
    return _IMG_WITHOUT_SRC.sub("", cleaned) if own else cleaned
