"""Confirm an import against current data and write it as one transaction."""

from __future__ import annotations

import logging
from collections.abc import Collection
from dataclasses import dataclass
from datetime import datetime

from django.db import transaction

from apps.portability.importers import IMPORTERS, ImportContext, RowError
from apps.portability.parse import Upload
from apps.portability.selectors import Preview, preview_import
from apps.vault.selectors import VaultError
from shared.privacy import PrivacyMode

logger = logging.getLogger(__name__)


class PreviewChanged(VaultError):
    public_message = (
        "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện hay người mà file nhắc tới). "
        "Xem lại rồi bấm Nhập."
    )

    def __init__(self, preview: Preview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


class NothingChosen(VaultError):
    public_message = "Chưa chọn dòng nào để nhập."

    def __init__(self, preview: Preview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


class ImportHasErrors(VaultError):
    public_message = "File có lỗi. Sửa file rồi tải lên lại."

    def __init__(self, preview: Preview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


class RowWriteFailed(VaultError):
    public_message = "Chưa có dòng nào được ghi."

    def __init__(self, preview: Preview) -> None:
        super().__init__(self.public_message)
        self.preview = preview


@dataclass(frozen=True)
class ImportResult:
    written: int
    skipped: int
    noun: str

    @property
    def message(self) -> str:
        skipped = f", bỏ qua {self.skipped} dòng" if self.skipped else ""
        return f"Đã nhập {self.written} {self.noun}{skipped}."


def run_import(
    module: str,
    *,
    mode: PrivacyMode,
    now: datetime,
    upload: Upload,
    chosen: Collection[int],
    fingerprint: str,
) -> ImportResult:
    # SQLite starts an IMMEDIATE transaction, so another writer cannot invalidate a preview
    # between the confirmation and the first insert.
    with transaction.atomic():
        preview = preview_import(module, mode=mode, upload=upload)
        if fingerprint != preview.fingerprint:
            raise PreviewChanged(preview)
        if preview.error_count:
            raise ImportHasErrors(preview)
        selected = [
            (row, checked)
            for row, checked in zip(preview.rows, preview.checked, strict=True)
            if row.number in chosen
        ]
        if not selected:
            raise NothingChosen(preview)
        importer = IMPORTERS.get(module)
        context = ImportContext(people=preview.people.copy())
        for row, checked in selected:
            try:
                importer.write(checked.values, mode=mode, now=now, context=context)
            except VaultError as error:
                failed = preview.with_error(row.number, RowError(None, error.public_message))
                raise RowWriteFailed(failed) from None
    result = ImportResult(len(selected), len(preview.rows) - len(selected), importer.noun)
    logger.info(
        "import module=%s file_kind=%s written=%d skipped=%d",
        module,
        upload.file_kind,
        result.written,
        result.skipped,
    )
    return result
