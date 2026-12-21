"""The markdown text of an export file (docs/modules/portability.md → What a file looks
like). Pure functions: no models, no mode; callers pass rows already filtered."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence

EMPTY = "Không có mục nào."
_PUBLIC_SCOPE = "chỉ mục công khai"
_PRIVATE_SCOPE = "gồm cả mục riêng tư"
_EXPORT_SUMMARY_RE = re.compile(
    rf"^Xuất lúc \d{{4}}-\d{{2}}-\d{{2}} \d{{2}}:\d{{2}} \(giờ Việt Nam\) · \d+ mục · "
    rf"(?:{_PUBLIC_SCOPE}|{_PRIVATE_SCOPE})[ \t]*$",
    re.MULTILINE,
)


def summary_line(*, stamp: str, count: int, include_private: bool) -> str:
    scope = _PRIVATE_SCOPE if include_private else _PUBLIC_SCOPE
    return f"Xuất lúc {stamp} (giờ Việt Nam) · {count} mục · {scope}"


def has_export_summary(body: str) -> bool:
    """True when the normalised body contains this app's export summary as a whole line."""
    return _EXPORT_SUMMARY_RE.search(body) is not None


def cell(value: str) -> str:
    """One table cell: NFC, every run of white space (line breaks too) as one space, and
    the characters that would break the table escaped."""
    text = " ".join(unicodedata.normalize("NFC", value).split())
    return text.replace("\\", "\\\\").replace("|", "\\|")


def _line(values: Sequence[str]) -> str:
    return "| " + " | ".join(values) + " |"


def markdown_file(
    *, title: str, summary: str, columns: Sequence[str], rows: Sequence[Sequence[str]]
) -> str:
    parts = [f"# {title}", "", summary, ""]
    if rows:
        parts.append(_line([cell(c) for c in columns]))
        parts.append("|" + ":---|" * len(columns))
        parts.extend(_line([cell(value) for value in row]) for row in rows)
    else:
        parts.append(EMPTY)
    return "\n".join(parts) + "\n"
