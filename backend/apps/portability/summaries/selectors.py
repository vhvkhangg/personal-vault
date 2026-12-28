"""Mode-aware reads for AI summaries: prompt building, export, and diff preview
(docs/modules/work-parts.md → Summaries with an AI)."""

from __future__ import annotations

import json
import logging
from dataclasses import dataclass, field
from hashlib import sha256
from uuid import UUID

from apps.portability.selectors import OWN_REQUEST_SITES, CrossSiteExportRefused, ExportFile
from apps.portability.summaries.diff import (
    RowState,
    StoredArc,
    SummaryRow,
    part_row,
    sort_rows,
    stage_row,
    work_text_row,
)
from apps.portability.summaries.parse import read_answer
from apps.portability.summaries.text import (
    ParsedAnswer,
    ParseError,
    PartLine,
    PromptScope,
    StageLine,
    export_document,
    parts_prompt,
    whole_prompt,
)
from apps.portability.summaries.works import WORKS, StoredPart, StoredWork, WorkText
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode
from shared.text import normalize_name

logger = logging.getLogger(__name__)

PROMPT_FILE_NAME = "tom-tat.md"
PROMPT_NSFW_FILE_NAME = "tom-tat-nsfw.md"
EXPORT_FILE_NAME = "tom-tat-da-co.md"
EXPORT_NSFW_FILE_NAME = "tom-tat-da-co-nsfw.md"


@dataclass(frozen=True)
class PromptResult:
    scope: PromptScope
    text: str
    nsfw: bool


@dataclass(frozen=True)
class SummaryPreview:
    entry_id: UUID
    kind: str
    work_word: str
    rows: tuple[SummaryRow, ...]
    errors: tuple[ParseError, ...]
    name_warning: str
    new_count: int
    change_count: int
    same_count: int
    fingerprint: str
    parsed: ParsedAnswer = field(repr=False)
    work: StoredWork = field(repr=False)
    arcs_by_norm: dict[str, StoredArc] = field(repr=False)
    parts_by_key: dict[str, StoredPart] = field(repr=False)

    @property
    def summary_line(self) -> str:
        return f"{self.new_count} mới · {self.change_count} thay · {self.same_count} giống."

    @property
    def has_changes(self) -> bool:
        return (self.new_count + self.change_count) > 0


def _check_fetch_site(fetch_site: str | None) -> None:
    if fetch_site is not None and fetch_site not in OWN_REQUEST_SITES:
        raise CrossSiteExportRefused


def load_summary_work(entry_id: UUID, *, mode: PrivacyMode) -> tuple[WorkText, StoredWork]:
    """Resolve a visible live work and its registered strategy; non-works and hidden answer 404."""
    entry = vault.get_entry(entry_id, mode=mode)
    work_text = WORKS.get(entry.kind)
    return work_text, work_text.load(entry_id, mode=mode)


def build_prompt(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    scope: PromptScope | None = None,
    first_text: str | None = None,
    last_text: str | None = None,
) -> PromptResult:
    """Build the AI prompt for `entry_id` using defaults or the owner's chosen scope and bounds."""
    work_text, work = load_summary_work(entry_id, mode=mode)
    chosen_scope = work.default_scope if scope is None else scope
    default_first, default_last = work.default_range or ("", "")
    shown_first = default_first if first_text is None else first_text
    shown_last = default_last if last_text is None else last_text

    if chosen_scope is PromptScope.WHOLE:
        part_summaries = [
            PartLine(p.key, p.label, p.title, p.summary) for p in work.parts if p.summary
        ]
        text = whole_prompt(
            words=work_text.words,
            title=work.primary_name,
            meta_line=work.meta_line,
            part_summaries=part_summaries,
            stage_example=work.stage_example,
        )
    else:
        selected = work_text.places_between(entry_id, shown_first, shown_last, mode=mode)
        text = parts_prompt(
            words=work_text.words,
            title=work.primary_name,
            meta_line=work.meta_line,
            parts=selected,
            stage_example=work.stage_example,
        )
    return PromptResult(scope=chosen_scope, text=text, nsfw=work.nsfw)


def download_prompt(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    fetch_site: str | None,
    scope: PromptScope | None = None,
    first_text: str | None = None,
    last_text: str | None = None,
) -> ExportFile:
    """Return `tom-tat.md` (or `tom-tat-nsfw.md` for an NSFW work) for a same-app request."""
    _check_fetch_site(fetch_site)
    result = build_prompt(
        entry_id, mode=mode, scope=scope, first_text=first_text, last_text=last_text
    )
    logger.info("summary_prompt_download entry=%s scope=%s", entry_id, result.scope.value)
    file_name = PROMPT_NSFW_FILE_NAME if result.nsfw else PROMPT_FILE_NAME
    return ExportFile(file_name=file_name, text=result.text)


def export_summaries(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    fetch_site: str | None,
) -> ExportFile:
    """Export every summary, idea and stage written so far for `entry_id`."""
    _check_fetch_site(fetch_site)
    work_text, work = load_summary_work(entry_id, mode=mode)
    arcs = vault.list_arcs(entry_id, mode=mode)
    text = export_document(
        words=work_text.words,
        title=work.primary_name,
        meta_line=work.meta_line,
        summary=work.summary,
        ideas=work.ideas,
        stages=[StageLine(arc.name, arc.work_range, arc.summary) for arc in arcs],
        parts=[PartLine(p.key, p.label, p.title, p.summary) for p in work.parts if p.summary],
        include_parts_section=work.has_parts,
    )
    logger.info("summary_export entry=%s", entry_id)
    file_name = EXPORT_NSFW_FILE_NAME if work.nsfw else EXPORT_FILE_NAME
    return ExportFile(file_name=file_name, text=text)


def preview_summaries(entry_id: UUID, *, mode: PrivacyMode, text: str) -> SummaryPreview:
    """Compare a pasted or uploaded AI answer against the current visible state of `entry_id`."""
    work_text, work = load_summary_work(entry_id, mode=mode)
    arcs_by_norm = {
        arc.normalized: StoredArc(
            pk=arc.pk,
            rev=arc.rev,
            name=arc.name,
            normalized=arc.normalized,
            work_range=arc.work_range,
            summary=arc.summary,
        )
        for arc in vault.list_arcs(entry_id, mode=mode)
    }
    parts_by_key = {part.key: part for part in work.parts}

    parsed = read_answer(text, work_text.words)
    errors = list(parsed.errors)
    for part in parsed.parts:
        problem = work_text.check_parsed_part(work, part)
        if problem is not None:
            errors.append(ParseError(part.line, problem))
    errors.sort(key=lambda err: (err.line is None, err.line or 0))

    if errors:
        return SummaryPreview(
            entry_id=entry_id,
            kind=work.kind,
            work_word=work_text.words.work_word,
            rows=(),
            errors=tuple(errors),
            name_warning="",
            new_count=0,
            change_count=0,
            same_count=0,
            fingerprint="",
            parsed=parsed,
            work=work,
            arcs_by_norm=arcs_by_norm,
            parts_by_key=parts_by_key,
        )

    known_names = {normalize_name(name) for name in work.all_names}
    name_warning = ""
    if parsed.title and normalize_name(parsed.title) not in known_names:
        name_warning = (
            f"Bài này ghi tên “{parsed.title}”. "
            f"Kiểm tra lại có đúng {work_text.words.work_word} không."
        )

    stages_by_key = {f"arc:{s.normalized}": s for s in parsed.stages}
    parts_parsed_by_key = {f"part:{p.key}": p for p in parsed.parts}

    built_rows: list[SummaryRow] = []
    touched: list[list[object]] = []
    for item_kind, key in parsed.order:
        if item_kind == "summary" and parsed.summary is not None:
            row, state_token = work_text_row(
                key="summary",
                label="Tóm tắt toàn bộ",
                existing=work.summary,
                incoming=parsed.summary,
                rev=work.rev,
            )
        elif item_kind == "ideas" and parsed.ideas is not None:
            row, state_token = work_text_row(
                key="ideas",
                label="Ý tưởng để học",
                existing=work.ideas,
                incoming=parsed.ideas,
                rev=work.rev,
            )
        elif item_kind == "stage":
            stage_item = stages_by_key[key]
            row, state_token = stage_row(
                stage_item,
                arcs_by_norm.get(stage_item.normalized),
                style=work_text.words.range_style,
            )
        else:
            part_item = parts_parsed_by_key[key]
            row, state_token = part_row(part_item, parts_by_key.get(part_item.key))
        built_rows.append(row)
        touched.append(state_token)

    ordered = sort_rows(built_rows)
    new_count = sum(1 for row in ordered if row.state is RowState.NEW)
    change_count = sum(1 for row in ordered if row.state is RowState.CHANGE)
    same_count = sum(1 for row in ordered if row.state is RowState.SAME)

    fp_payload = json.dumps(
        [
            mode.value,
            entry_id.hex,
            sha256(text.encode("utf-8")).hexdigest(),
            work.uses_volumes,
            name_warning,
            [(row.key, row.state.value) for row in ordered],
            touched,
        ],
        separators=(",", ":"),
    )
    fingerprint = sha256(fp_payload.encode("utf-8")).hexdigest()
    return SummaryPreview(
        entry_id=entry_id,
        kind=work.kind,
        work_word=work_text.words.work_word,
        rows=ordered,
        errors=(),
        name_warning=name_warning,
        new_count=new_count,
        change_count=change_count,
        same_count=same_count,
        fingerprint=fingerprint,
        parsed=parsed,
        work=work,
        arcs_by_norm=arcs_by_norm,
        parts_by_key=parts_by_key,
    )
