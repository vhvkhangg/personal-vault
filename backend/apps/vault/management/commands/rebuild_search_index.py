"""`manage.py rebuild_search_index`: rebuild every search document.

For development and after a change to the indexing rules (docs/modules/vault.md →
Slice 7). Writes only the search tables, never a record; logs no content.
"""

from __future__ import annotations

from typing import Any

from django.core.management.base import BaseCommand

from apps.vault import services


class Command(BaseCommand):
    help = "Dựng lại chỉ mục tìm kiếm từ mọi mục, gồm đoạn của truyện, phim và địa điểm."

    def handle(self, *args: Any, **options: Any) -> None:
        services.rebuild_search_index()
        if options["verbosity"]:
            self.stdout.write("Đã dựng lại chỉ mục tìm kiếm.")
