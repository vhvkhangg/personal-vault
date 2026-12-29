from __future__ import annotations

from collections.abc import Iterator

from django.utils import timezone

from apps.location import selectors
from apps.location.displays import coordinates_text
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared import partial_date
from shared.privacy import PrivacyMode

COLUMNS = (
    "Tên", "Tên khác", "Loại", "Trạng thái", "Ghé gần nhất", "Địa chỉ", "Quốc gia",
    "Tọa độ", "Điểm", "Yêu thích", "Tag", "Cập nhật", "Nhận xét",
)  # fmt: skip


def place_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    places = selectors.list_places(mode=mode)
    other_names = vault.other_names_by_entry(places, mode=mode)
    tags = vault.tags_by_entry(places, mode=mode)
    for place in places:
        yield ExportRow(
            cells=(
                getattr(place, vault.PRIMARY_NAME, None) or "",
                "; ".join(other_names.get(place.pk, [])),
                place.get_place_type_display(),
                place.get_status_display(),
                partial_date.show(place.last_visited_on),
                selectors.address_text(place),
                place.country.name_vi if place.country else "",
                coordinates_text(place),
                "" if place.rating is None else str(place.rating),
                "★" if place.favorite else "",
                ", ".join(tags.get(place.pk, [])),
                timezone.localtime(place.updated_at).strftime("%d/%m/%Y"),
                place.review,
            ),
        )


EXPORTER = Exporter(module="places", title="Địa điểm", columns=COLUMNS, rows=place_rows)
