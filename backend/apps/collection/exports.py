from collections.abc import Iterator
from functools import partial

from django.utils import timezone

from apps.collection import selectors
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode

COLUMNS = (
    "Tên", "Tên khác", "Tag", "Yêu thích", "Cập nhật", "Điều kiện", "Số mục", "Các mục", "Mô tả",
)  # fmt: skip


def _item_line(item: selectors.ItemView) -> str:
    line = f"{item.rank}. {item.entry.name} ({item.entry.kind_label})"
    return f"{line} — {item.note}" if item.note else line


def collection_rows(*, mode: PrivacyMode, only_nsfw: bool = False) -> Iterator[ExportRow]:
    collections = selectors.list_collections(mode=mode, only_nsfw=only_nsfw)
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
                selectors.rule_text(row.rule, mode=mode),
                str(len(items)),
                "; ".join(_item_line(item) for item in items),
                row.description,
            ),
        )


EXPORTER = Exporter(
    module="collections",
    title="Bộ sưu tập",
    columns=COLUMNS,
    rows=collection_rows,
    nsfw_rows=partial(collection_rows, only_nsfw=True),
)
