"""Test helpers for `fiction`. Synthetic data only; they call the services."""

from __future__ import annotations

from datetime import UTC, datetime

from apps.fiction import services
from apps.fiction.models import Fiction, FictionFormat
from apps.vault.models import NameLanguage
from apps.vault.services import NewName, WorkData
from shared.privacy import PrivacyMode
from shared.work_place import Place

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def make_fiction(
    name: str = "Truyện thử",
    *,
    format: FictionFormat = FictionFormat.TEXT,
    chapter_count: int | None = None,
    volume_chapters: str = "",
    progress: Place | None = None,
    work: WorkData | None = None,
    nsfw: bool = False,
    at: datetime = T0,
) -> Fiction:
    """A story created with the PIN entered (an NSFW one needs it)."""
    return services.create_fiction(
        mode=PrivacyMode.PRIVATE,
        now=at,
        names=[NewName(name, NameLanguage.VI)],
        format=format,
        chapter_count=chapter_count,
        volume_chapters=volume_chapters,
        progress=progress,
        work=work or WorkData(),
        nsfw=nsfw,
    )
