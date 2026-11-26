"""The markdown text of an export file (docs/modules/portability.md → What a file looks
like). Pure functions: no models, no mode; callers pass rows already filtered."""

from __future__ import annotations

import unicodedata
from collections.abc import Sequence

EMPTY = "Không có mục nào."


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
