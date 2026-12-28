"""Pure prompt generation, full export, and heading/escape helpers for AI summaries
(docs/modules/work-parts.md → Summaries with an AI). No Django imports."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from enum import StrEnum

from shared.work_place import RangeStyle, WorkRange, show_range

MAX_PROMPT_PARTS = 200
MAX_IMPORT_ITEMS = 1000
NAME_MAX_LENGTH = 200

NO_SECTION_ERROR = "Không thấy mục nào của mẫu. Bài cần giữ các dòng như “## Tóm tắt toàn bộ”."
TOO_MANY_ITEMS_ERROR = "Bài có quá 1.000 mục. Chia thành nhiều phần, mỗi phần giữ dòng “# …” ở đầu."

_HEADING_ESCAPE_RE = re.compile(r"^\\*#{1,3} ")
_HEADING_UNESCAPE_RE = re.compile(r"^\\+#{1,3} ")
_TRAILING_PARENS_RE = re.compile(r"^(?P<head>.*?)\s*\((?P<inner>[^()]*)\)\Z")


class PromptScope(StrEnum):
    PARTS = "parts"
    WHOLE = "whole"


@dataclass(frozen=True)
class WorkWords:
    """Words, range rules and place parser for one kind of work (story or film)."""

    work_word: str
    part_word: str
    parts_label: str
    whole_label: str
    parts_section: str
    stage_example_range: str
    range_error: str
    too_many_parts_error: str
    bad_part_line_example: str
    bad_stage_line_example: str
    range_help: str
    range_style: RangeStyle
    parse_part_place: Callable[[str], tuple[str, str]]
    looks_like_part: Callable[[str], bool]


@dataclass(frozen=True)
class PartLine:
    key: str
    label: str
    title: str = ""
    summary: str = ""


@dataclass(frozen=True)
class StageLine:
    name: str
    work_range: WorkRange | None = None
    summary: str = ""


@dataclass(frozen=True)
class ParseError:
    line: int | None
    message: str


@dataclass(frozen=True)
class ParsedStage:
    line: int
    name: str
    normalized: str
    work_range: WorkRange | None
    summary: str


@dataclass(frozen=True)
class ParsedPart:
    line: int
    key: str
    label: str
    title: str | None
    summary: str


@dataclass(frozen=True)
class ParsedAnswer:
    title: str | None = None
    summary: str | None = None
    ideas: str | None = None
    stages: tuple[ParsedStage, ...] = ()
    parts: tuple[ParsedPart, ...] = ()
    errors: tuple[ParseError, ...] = ()
    order: tuple[tuple[str, str], ...] = ()


# --- shared escaping / heading pairs ------------------------------------------------------


def one_line(text: str) -> str:
    """Collapse any line breaks and whitespace to single spaces in NFC."""
    return " ".join(unicodedata.normalize("NFC", text).split())


def _escape_heading_line(line: str) -> str:
    return f"\\{line}" if _HEADING_ESCAPE_RE.match(line) else line


def unescape_heading_line(line: str) -> str:
    return line[1:] if _HEADING_UNESCAPE_RE.match(line) else line


def escape_summary(text: str) -> str:
    """Escape `# `, `## `, `### ` lines (and already-escaped ones) so export round-trips."""
    if not text:
        return ""
    return "\n".join(_escape_heading_line(line) for line in text.split("\n"))


def escape_ideas(text: str) -> str:
    """Escape `# `, `## `, already-escaped headings, and any `### ` with no text under it."""
    if not text:
        return ""
    lines = text.split("\n")
    escaped: list[str] = []
    for index, line in enumerate(lines):
        if line.startswith("### "):
            has_body = False
            for later in lines[index + 1 :]:
                if later.startswith("### "):
                    break
                if later.strip():
                    has_body = True
                    break
            escaped.append(line if has_body else f"\\{line}")
        else:
            escaped.append(_escape_heading_line(line))
    return "\n".join(escaped)


def heading_looks_like_part(heading: str, words: WorkWords) -> bool:
    """True when the text before `:` looks like a chapter or episode for `words`."""
    return words.looks_like_part(heading.split(":", 1)[0])


def format_stage_heading(name: str, work_range: WorkRange | None, *, words: WorkWords) -> str:
    """Render a stage heading so `(...)` endings and part-like names survive a round trip."""
    cleaned = one_line(name)
    if work_range is not None:
        return f"{cleaned} ({show_range(work_range, style=words.range_style, separator=' - ')})"
    if _TRAILING_PARENS_RE.match(cleaned) or heading_looks_like_part(cleaned, words):
        return f"{cleaned} ()"
    return cleaned


def split_stage_heading(text: str) -> tuple[str, str | None, bool]:
    """Inverse of `format_stage_heading`: returns `(name, range_text, has_parens)`."""
    stripped = text.strip()
    match = _TRAILING_PARENS_RE.match(stripped)
    if match is None:
        return stripped, None, False
    head = match.group("head").strip()
    inner = match.group("inner").strip()
    return (head, None, True) if not inner else (head, inner, True)


# --- prompt & export builders -------------------------------------------------------------


def _instructions(words: WorkWords, *, include_part_length: bool) -> list[str]:
    lines = [
        f"Bạn hãy tóm tắt {words.work_word} dưới đây bằng tiếng Việt, "
        "theo đúng các tiêu đề có sẵn.",
        (
            f"- Kể cả tình tiết quan trọng và kết {words.work_word}. "
            f"Chỉ viết điều có trong {words.work_word}; không biết thì để trống mục đó."
        ),
    ]
    if include_part_length:
        lines.append(f"- Mỗi {words.part_word} khoảng 100 đến 200 từ.")
    lines.extend(
        [
            (
                f"- Giai đoạn là một sự kiện hoặc một chặng của {words.work_word}. "
                f"Thay dòng mẫu “Tên giai đoạn” bằng tên và khoảng {words.part_word} thật, "
                "có bao nhiêu giai đoạn thì ghi bấy nhiêu dòng."
            ),
            (
                "- Giữ nguyên các dòng khác bắt đầu bằng #. "
                "Trả lời bằng một khối markdown, không thêm lời ngoài."
            ),
        ]
    )
    return lines


def _header_block(title: str, meta_line: str) -> str:
    heading = f"# {one_line(title)}"
    cleaned_meta = one_line(meta_line)
    return f"{heading}\n{cleaned_meta}" if cleaned_meta else heading


def _part_heading(part: PartLine) -> str:
    title = one_line(part.title)
    return f"### {part.label}: {title}" if title else f"### {part.label}"


def parts_prompt(
    *,
    words: WorkWords,
    title: str,
    meta_line: str,
    parts: Sequence[PartLine],
    stage_example: str,
) -> str:
    """The 'Từng chương' / 'Từng tập' text given to an AI chat."""
    blocks = [
        "\n".join(_instructions(words, include_part_length=True)),
        _header_block(title, meta_line),
        f"## Giai đoạn\n### Tên giai đoạn ({stage_example})",
        "\n".join([f"## {words.parts_section}", *(_part_heading(part) for part in parts)]),
    ]
    return "\n\n".join(blocks)


def whole_prompt(
    *,
    words: WorkWords,
    title: str,
    meta_line: str,
    part_summaries: Sequence[PartLine],
    stage_example: str,
) -> str:
    """The 'Cả truyện' / 'Cả phim' text, with written chapter/episode summaries above `# `."""
    blocks = ["\n".join(_instructions(words, include_part_length=False))]
    above = [
        f"{part.label}: {escape_summary(part.summary)}" for part in part_summaries if part.summary
    ]
    if above:
        blocks.append("\n".join(above))
    blocks.extend(
        [
            _header_block(title, meta_line),
            "## Tóm tắt toàn bộ",
            "## Ý tưởng để học\n### Thế giới\n### Nhân vật\n### Xung đột\n### Bất ngờ",
            f"## Giai đoạn\n### Tên giai đoạn ({stage_example})",
        ]
    )
    return "\n\n".join(blocks)


def export_document(
    *,
    words: WorkWords,
    title: str,
    meta_line: str,
    summary: str,
    ideas: str,
    stages: Sequence[StageLine],
    parts: Sequence[PartLine],
    include_parts_section: bool,
) -> str:
    """Export everything written so far in the exact format that `read_answer` reads back."""
    blocks = [_header_block(title, meta_line)]
    blocks.append(
        f"## Tóm tắt toàn bộ\n{escape_summary(summary)}" if summary else "## Tóm tắt toàn bộ"
    )
    blocks.append(f"## Ý tưởng để học\n{escape_ideas(ideas)}" if ideas else "## Ý tưởng để học")

    stage_lines = ["## Giai đoạn"]
    for stage in stages:
        heading = format_stage_heading(stage.name, stage.work_range, words=words)
        stage_lines.append(f"### {heading}")
        if stage.summary:
            stage_lines.append(escape_summary(stage.summary))
    blocks.append("\n".join(stage_lines))

    if include_parts_section:
        part_lines = [f"## {words.parts_section}"]
        for part in parts:
            if not part.summary:
                continue
            part_lines.append(_part_heading(part))
            part_lines.append(escape_summary(part.summary))
        blocks.append("\n".join(part_lines))

    return "\n\n".join(blocks)
