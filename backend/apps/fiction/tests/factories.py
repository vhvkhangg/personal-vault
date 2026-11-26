"""Test helpers for `fiction`. Synthetic data only; they call the services."""

from __future__ import annotations

from datetime import UTC, datetime

from apps.fiction import services
from apps.fiction.models import Fiction, FictionFormat
from apps.vault.models import NameLanguage
from apps.vault.services import NewName, WorkData
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def make_fiction(
    name: str = "Truyện thử",
    *,
    format: FictionFormat = FictionFormat.TEXT,
    work: WorkData | None = None,
    nsfw: bool = False,
    override: Sensitivity | None = None,
    at: datetime = T0,
) -> Fiction:
    """A story created in PRIVATE mode (any sensitivity is allowed there)."""
    return services.create_fiction(
        mode=PrivacyMode.PRIVATE,
        now=at,
        names=[NewName(name, NameLanguage.VI)],
        format=format,
        work=work or WorkData(),
        nsfw=nsfw,
        sensitivity_override=override,
    )
