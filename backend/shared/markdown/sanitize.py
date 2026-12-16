"""HTML allow-list for the Reader's Markdown and raw HTML."""

import re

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
    "a": {"href", "title", "target", "class"},
    "div": {"class", "style", "title", "data-callout"},
    "details": {"class", "data-callout", "open"},
    "ol": {"start"},
}
_CLASSES = {
    "internal-link",
    "missing-heading",
    "missing-link",
    "file-link",
    "embed-link",
    "file-embed",
    "remote-image",
    "external-link",
    "math",
    "math-inline",
    "math-block",
    "mermaid",
    "callout",
    "callout-title",
    "callout-content",
}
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


def _filter_attribute(tag: str, attr: str, value: str) -> str | None:
    if attr == "class":
        return (
            " ".join(
                word
                for word in value.split()
                if word in _CLASSES
                or (
                    tag == "code"
                    and word.startswith("language-")
                    and FENCE_LANGUAGE.fullmatch(word[9:])
                )
            )
            or None
        )
    if attr == "id" and not re.fullmatch(r"h-[0-9]+", value):
        return None
    if attr == "data-callout" and not CALLOUT_TYPE.fullmatch(value):
        return None
    if attr == "target" and value != "_blank":
        return None
    if attr == "start" and not re.fullmatch(r"[0-9]+", value):
        return None
    return value


def sanitize_html(html: str) -> str:
    return nh3.clean(
        html,
        tags=_TAGS,
        attributes=_ATTRIBUTES,
        attribute_filter=_filter_attribute,
        filter_style_properties=_STYLES,
        url_schemes=WEB_SCHEMES,
        link_rel="noopener noreferrer",
        strip_comments=True,
    )
