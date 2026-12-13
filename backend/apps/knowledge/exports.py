from __future__ import annotations

from collections.abc import Iterator

from django.utils import timezone

from apps.knowledge import selectors
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode, Sensitivity

COLUMNS = ("Tiêu đề", "Tên khác", "Tag", "Yêu thích", "Cập nhật", "Nội dung")


def note_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    notes = selectors.list_notes(mode=mode)
    other_names = vault.other_names_by_entry(notes, mode=mode)
    tags = vault.tags_by_entry(notes, mode=mode)
    for note in notes:
        yield ExportRow(
            cells=(
                getattr(note, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(note.pk, [])),
                ", ".join(tags.get(note.pk, [])),
                "★" if note.favorite else "",
                timezone.localtime(note.updated_at).strftime("%d/%m/%Y"),
                note.body,
            ),
            private=vault.annotated_sensitivity(note) is not Sensitivity.PUBLIC,
        )


EXPORTER = Exporter(module="notes", title="Ghi chú", columns=COLUMNS, rows=note_rows)
