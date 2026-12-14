from collections.abc import Iterator

from django.utils import timezone

from apps.collection import selectors
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode, Sensitivity

COLUMNS = ("Tên", "Tên khác", "Tag", "Yêu thích", "Cập nhật", "Số mục", "Các mục", "Mô tả")


def _item_line(item: selectors.ItemView) -> str:
    line = f"{item.rank}. {item.entry.name} ({item.entry.kind_label})"
    return f"{line} — {item.note}" if item.note else line


def collection_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    collections = selectors.list_collections(mode=mode)
    other_names = vault.other_names_by_entry(collections, mode=mode)
    tags = vault.tags_by_entry(collections, mode=mode)
    for row in collections:
        items = selectors.list_items(row.pk, mode=mode)
        yield ExportRow(
            cells=(
                getattr(row, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(row.pk, [])),
                ", ".join(tags.get(row.pk, [])),
                "★" if row.favorite else "",
                timezone.localtime(row.updated_at).strftime("%d/%m/%Y"),
                str(len(items)),
                "; ".join(_item_line(item) for item in items),
                row.description,
            ),
            private=vault.annotated_sensitivity(row) is not Sensitivity.PUBLIC
            or any(item.entry_sensitivity is not Sensitivity.PUBLIC for item in items),
        )


EXPORTER = Exporter(module="collections", title="Bộ sưu tập", columns=COLUMNS, rows=collection_rows)
