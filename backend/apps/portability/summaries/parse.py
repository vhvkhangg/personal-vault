"""Pure reader for AI summary replies and exported summary files (no Django imports)."""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Sequence
from enum import StrEnum

from apps.portability.summaries.text import (
    MAX_IMPORT_ITEMS,
    NAME_MAX_LENGTH,
    NO_SECTION_ERROR,
    TOO_MANY_ITEMS_ERROR,
    ParsedAnswer,
    ParsedPart,
    ParsedStage,
    ParseError,
    WorkWords,
    heading_looks_like_part,
    one_line,
    split_stage_heading,
    unescape_heading_line,
)
from shared.text import clean_multiline, has_letter_or_digit, normalize_name
from shared.work_place import WorkRange, read_range

_OUTSIDE_ITEM_TEMPLATE = (
    "Dòng {line}: đoạn này chưa thuộc mục nào. Đặt nó dưới một dòng “## …” hoặc “### …”."
)
_MISPLACED_PART_TEMPLATE = "Dòng {line}: “### {heading}” phải nằm dưới dòng “## {section}”."
_TITLE_TOO_LONG_TEMPLATE = "Dòng {line}: Tên tối đa 200 ký tự."
_STAGE_NAME_TOO_LONG_TEMPLATE = "Dòng {line}: Tên giai đoạn cần có chữ hoặc số, tối đa 200 ký tự."
_OPEN_FENCE_RE = re.compile(r"^(`{3,})[^`]*\Z")
_META_PREFIXES = ("tên khác:", "tác giả:", "đạo diễn:")


class _Section(StrEnum):
    WHOLE = "whole"
    IDEAS = "ideas"
    STAGES = "stages"
    PARTS = "parts"
    UNKNOWN = "unknown"


def _section_key(text: str) -> str:
    return one_line(text).casefold()


def _read_ideas_body(raw_lines: Sequence[str]) -> str:
    """Keep `### ` headings that have non-blank text under them; drop empty ones and unescape."""
    prefix: list[str] = []
    segments: list[tuple[str, list[str]]] = []
    for line in raw_lines:
        if line.startswith("### "):
            segments.append((line, []))
        elif segments:
            segments[-1][1].append(line)
        else:
            prefix.append(line)
    kept = [unescape_heading_line(line) for line in prefix]
    for heading, body in segments:
        if any(line.strip() for line in body):
            kept.append(heading)
            kept.extend(unescape_heading_line(line) for line in body)
    return clean_multiline("\n".join(kept))


def _strip_preamble_and_fence(lines: Sequence[str]) -> tuple[int, int] | None:
    """Return `(start, end)` after skipping preamble before first `# `/`## ` and matching fence."""
    open_fence = 0
    start: int | None = None
    for idx, line in enumerate(lines):
        if line.startswith(("# ", "## ")):
            start = idx
            break
        stripped = line.strip()
        if open_fence == 0:
            match = _OPEN_FENCE_RE.match(stripped)
            if match is not None:
                open_fence = len(match.group(1))
        elif stripped and set(stripped) == {"`"} and len(stripped) >= open_fence:
            open_fence = 0
    if start is None:
        return None
    end = len(lines)
    if open_fence > 0:
        for idx in range(len(lines) - 1, start - 1, -1):
            stripped = lines[idx].strip()
            if stripped:
                if set(stripped) == {"`"} and len(stripped) >= open_fence:
                    end = idx
                break
    return start, end


def read_answer(text: str, words: WorkWords) -> ParsedAnswer:
    """Parse an AI reply or exported markdown file into structured items or line-numbered errors."""
    normalized = (
        unicodedata.normalize("NFC", text.removeprefix("\ufeff"))
        .replace("\r\n", "\n")
        .replace("\r", "\n")
    )
    lines = normalized.split("\n")
    bounds = _strip_preamble_and_fence(lines)
    if bounds is None:
        return ParsedAnswer(errors=(ParseError(None, NO_SECTION_ERROR),))
    start, end = bounds

    section_map = {
        _section_key("Tóm tắt toàn bộ"): _Section.WHOLE,
        _section_key("Ý tưởng để học"): _Section.IDEAS,
        _section_key("Giai đoạn"): _Section.STAGES,
        _section_key(words.parts_section): _Section.PARTS,
    }
    valid_sections = f"Tóm tắt toàn bộ, Ý tưởng để học, Giai đoạn, {words.parts_section}"

    title: str | None = None
    idx = start
    if lines[start].startswith("# "):
        title = lines[start][2:].strip()
        idx = start + 1
        while idx < end and not lines[idx].strip():
            idx += 1
        if idx < end and lines[idx].lstrip().casefold().startswith(_META_PREFIXES):
            idx += 1

    errors: list[ParseError] = []
    saw_section = False
    summary_text: str | None = None
    ideas_text: str | None = None
    stages: list[ParsedStage] = []
    parts: list[ParsedPart] = []
    order: list[tuple[str, str]] = []
    seen_stages: set[str] = set()
    seen_parts: set[str] = set()

    current_section: _Section | None = None
    section_line = 0
    section_body: list[str] = []
    item_line = 0
    item_heading: str | None = None
    item_body: list[str] = []
    in_stray = False

    def flush_item() -> None:
        nonlocal item_heading, item_body
        if item_heading is None:
            return
        heading = item_heading
        body_lines = item_body
        line_no = item_line
        item_heading = None
        item_body = []
        if current_section is _Section.STAGES:
            name_raw, range_raw, has_parens = split_stage_heading(heading)
            if not has_parens and heading_looks_like_part(heading, words):
                errors.append(
                    ParseError(
                        line_no,
                        _MISPLACED_PART_TEMPLATE.format(
                            line=line_no, heading=heading, section=words.parts_section
                        ),
                    )
                )
                return
            cleaned_name = one_line(name_raw)
            norm = normalize_name(cleaned_name)
            if not has_letter_or_digit(norm):
                errors.append(
                    ParseError(line_no, f"Dòng {line_no}: ghi như {words.bad_stage_line_example}.")
                )
                return
            if max(len(cleaned_name), len(norm)) > NAME_MAX_LENGTH:
                errors.append(
                    ParseError(line_no, _STAGE_NAME_TOO_LONG_TEMPLATE.format(line=line_no))
                )
                return
            work_range: WorkRange | None = None
            if range_raw is not None:
                try:
                    work_range = read_range(range_raw, style=words.range_style)
                except ValueError:
                    errors.append(
                        ParseError(
                            line_no, f"Dòng {line_no}: ghi như {words.bad_stage_line_example}."
                        )
                    )
                    return
            body = clean_multiline("\n".join(unescape_heading_line(raw) for raw in body_lines))
            if not body:
                return
            if norm in seen_stages:
                errors.append(ParseError(line_no, f"Dòng {line_no}: “{cleaned_name}” có hai lần."))
                return
            seen_stages.add(norm)
            stages.append(ParsedStage(line_no, cleaned_name, norm, work_range, body))
            order.append(("stage", f"arc:{norm}"))
        elif current_section is _Section.PARTS:
            if ":" in heading:
                place_raw, title_raw = heading.split(":", 1)
                part_title: str | None = one_line(title_raw) or None
            else:
                place_raw, part_title = heading, None
            try:
                key, label = words.parse_part_place(place_raw)
            except ValueError:
                errors.append(
                    ParseError(line_no, f"Dòng {line_no}: ghi như {words.bad_part_line_example}.")
                )
                return
            if part_title is not None and len(part_title) > NAME_MAX_LENGTH:
                errors.append(ParseError(line_no, _TITLE_TOO_LONG_TEMPLATE.format(line=line_no)))
                return
            body = clean_multiline("\n".join(unescape_heading_line(raw) for raw in body_lines))
            if not body:
                return
            if key in seen_parts:
                errors.append(ParseError(line_no, f"Dòng {line_no}: “{label}” có hai lần."))
                return
            seen_parts.add(key)
            parts.append(ParsedPart(line_no, key, label, part_title, body))
            order.append(("part", f"part:{key}"))

    def flush_section() -> None:
        nonlocal summary_text, ideas_text, section_body
        flush_item()
        if current_section is _Section.WHOLE:
            body = clean_multiline("\n".join(unescape_heading_line(raw) for raw in section_body))
            if body:
                if summary_text is not None:
                    errors.append(
                        ParseError(
                            section_line,
                            f"Dòng {section_line}: “Tóm tắt toàn bộ” có hai lần.",
                        )
                    )
                else:
                    summary_text = body
                    order.append(("summary", "summary"))
        elif current_section is _Section.IDEAS:
            body = _read_ideas_body(section_body)
            if body:
                if ideas_text is not None:
                    errors.append(
                        ParseError(
                            section_line,
                            f"Dòng {section_line}: “Ý tưởng để học” có hai lần.",
                        )
                    )
                else:
                    ideas_text = body
                    order.append(("ideas", "ideas"))
        section_body = []

    for pos in range(idx, end):
        lineno = pos + 1
        line = lines[pos]
        if line.startswith("# "):
            errors.append(
                ParseError(
                    lineno,
                    f"Dòng {lineno}: dòng tên “# …” chỉ ở đầu bài. "
                    f"Mỗi lần nhập một {words.work_word}.",
                )
            )
            in_stray = False
            continue
        if line.startswith("## "):
            flush_section()
            saw_section = True
            in_stray = False
            raw_name = line[3:].strip()
            section_line = lineno
            matched = section_map.get(_section_key(raw_name))
            if matched is None:
                current_section = _Section.UNKNOWN
                errors.append(
                    ParseError(
                        lineno,
                        f"Dòng {lineno}: không có mục “{raw_name}”. Các mục: {valid_sections}.",
                    )
                )
            else:
                current_section = matched
            continue
        if current_section is None:
            if line.strip() and not in_stray:
                errors.append(ParseError(lineno, _OUTSIDE_ITEM_TEMPLATE.format(line=lineno)))
                in_stray = True
        elif current_section is _Section.UNKNOWN:
            continue
        elif current_section is _Section.WHOLE:
            if line.startswith("### "):
                heading = line[4:].strip()
                if heading_looks_like_part(heading, words):
                    errors.append(
                        ParseError(
                            lineno,
                            _MISPLACED_PART_TEMPLATE.format(
                                line=lineno, heading=heading, section=words.parts_section
                            ),
                        )
                    )
                else:
                    section_body.append(line)
            else:
                section_body.append(line)
        elif current_section is _Section.IDEAS:
            section_body.append(line)
        else:
            if line.startswith("### "):
                flush_item()
                in_stray = False
                item_line = lineno
                item_heading = line[4:].strip()
                item_body = []
            elif item_heading is not None:
                item_body.append(line)
            elif line.strip() and not in_stray:
                errors.append(ParseError(lineno, _OUTSIDE_ITEM_TEMPLATE.format(line=lineno)))
                in_stray = True

    flush_section()
    if not saw_section:
        return ParsedAnswer(title=title, errors=(ParseError(None, NO_SECTION_ERROR),))
    if len(order) > MAX_IMPORT_ITEMS:
        errors.append(ParseError(None, TOO_MANY_ITEMS_ERROR))
    errors.sort(key=lambda err: (err.line is None, err.line or 0))
    return ParsedAnswer(
        title=title,
        summary=summary_text,
        ideas=ideas_text,
        stages=tuple(stages),
        parts=tuple(parts),
        errors=tuple(errors),
        order=tuple(order),
    )
