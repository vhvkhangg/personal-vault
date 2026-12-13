"""`manage.py load_reference_data`: add rows that `reference_data.json` has and the
database does not (after the file grows). Never changes or deletes a row, so the
owner's renames and "thường dùng" marks stay (docs/modules/vault.md → Slice 8).
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.vault import services


class Command(BaseCommand):
    help = "Thêm các quốc gia, ngôn ngữ và tiền tệ còn thiếu (tên bạn đã đổi được giữ nguyên)."

    def handle(self, *args: Any, **options: Any) -> None:
        services.load_reference_data()
        if options["verbosity"]:
            self.stdout.write("Đã nạp dữ liệu tham chiếu.")
