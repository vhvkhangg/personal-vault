"""Transactional write of confirmed AI summaries with one search/assistant index rebuild
(docs/modules/work-parts.md → Summaries with an AI)."""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime
from uuid import UUID

from django.db import transaction

from apps.portability.summaries.selectors import SummaryPreview, preview_summaries
from apps.portability.summaries.works import WORKS
from apps.vault import services as vault
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode

logger = logging.getLogger(__name__)


class SummaryPreviewChanged(VaultError):
    public_message = "Dữ liệu đã đổi từ lúc xem trước. Xem lại rồi bấm Nhập."

    def __init__(self, preview: SummaryPreview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


class SummaryNothingChosen(VaultError):
    public_message = "Chưa chọn dòng nào để nhập."

    def __init__(self, preview: SummaryPreview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


class EverythingSame(VaultError):
    public_message = "Mọi mục đều giống bản đang có, không có gì để nhập."

    def __init__(self, preview: SummaryPreview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


class SummaryHasErrors(VaultError):
    public_message = "Bài có lỗi. Sửa lỗi rồi xem trước lại."

    def __init__(self, preview: SummaryPreview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


class SummaryWriteFailed(VaultError):
    public_message = "Không ghi được bản tóm tắt này. Chưa có mục nào được ghi."

    def __init__(self, preview: SummaryPreview, detail: str = "") -> None:
        self.detail = detail or self.public_message
        super().__init__(self.detail)
        self.preview = preview


@dataclass(frozen=True)
class SummaryImportResult:
    written: int

    @property
    def message(self) -> str:
        return f"Đã nhập {self.written} mục."


@transaction.atomic
def import_summaries(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    now: datetime,
    text: str,
    chosen: Collection[str],
    fingerprint: str,
) -> SummaryImportResult:
    """Re-verify the preview inside one transaction, write all chosen items, and reindex once."""
    preview = preview_summaries(entry_id, mode=mode, text=text)
    if preview.errors:
        raise SummaryHasErrors(preview)
    if fingerprint != preview.fingerprint:
        raise SummaryPreviewChanged(preview)
    if not preview.has_changes:
        raise EverythingSame(preview)

    chosen_set = set(chosen)
    selected = [row for row in preview.rows if row.selectable and row.key in chosen_set]
    if not selected:
        raise SummaryNothingChosen(preview)

    work_text = WORKS.get(preview.kind)
    stages_by_key = {f"arc:{stage.normalized}": stage for stage in preview.parsed.stages}
    parts_by_key = {f"part:{part.key}": part for part in preview.parsed.parts}

    work_changes: dict[str, object] = {}
    for row in selected:
        if row.key == "summary" and preview.parsed.summary is not None:
            work_changes["summary"] = preview.parsed.summary
        elif row.key == "ideas" and preview.parsed.ideas is not None:
            work_changes["ideas"] = preview.parsed.ideas

    with vault.defer_index(entry_id):
        try:
            if work_changes:
                work_text.update_work(entry_id, mode=mode, now=now, changes=work_changes)
            for row in selected:
                if row.item_kind == "stage":
                    stage = stages_by_key[row.key]
                    existing_arc = preview.arcs_by_norm.get(stage.normalized)
                    if existing_arc is None:
                        vault.add_arc(
                            entry_id,
                            mode=mode,
                            name=stage.name,
                            first=None if stage.work_range is None else stage.work_range.first,
                            last=None if stage.work_range is None else stage.work_range.last,
                            summary=stage.summary,
                        )
                    else:
                        changes: dict[str, object] = {"summary": stage.summary}
                        if stage.work_range is not None:
                            changes["first"] = stage.work_range.first
                            changes["last"] = stage.work_range.last
                        vault.update_arc(existing_arc.pk, mode=mode, changes=changes)
                elif row.item_kind == "part":
                    part = parts_by_key[row.key]
                    existing_part = preview.parts_by_key.get(part.key)
                    work_text.write_part(
                        entry_id,
                        mode=mode,
                        existing_id=None if existing_part is None else existing_part.pk,
                        part=part,
                    )
        except VaultError as error:
            raise SummaryWriteFailed(preview, error.public_message) from None

    logger.info("summary_import entry=%s written=%d", entry_id, len(selected))
    return SummaryImportResult(written=len(selected))
