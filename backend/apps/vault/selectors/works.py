"""Shared reads for stories and films: text lines."""

from __future__ import annotations

from apps.vault.models import Work


def work_lines(work: Work) -> list[tuple[str, str]]:
    lines = [
        ("Quốc gia", work.country.name_vi if work.country else ""),
        ("Ngôn ngữ gốc", work.original_language.name_vi if work.original_language else ""),
        ("Năm", str(work.year) if work.year is not None else ""),
        ("Trạng thái phát hành", work.get_release_status_display()),
        ("Trạng thái", work.get_status_display()),
    ]
    return [(label, value) for label, value in lines if value]
