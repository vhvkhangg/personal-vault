"""Test helpers for `film`. Synthetic data only; they call the services."""

from __future__ import annotations

from datetime import UTC, datetime

from apps.film import services
from apps.film.models import Film, FilmFormat, FilmStyle
from apps.vault.models import NameLanguage
from apps.vault.services import NewName, WorkData
from shared.privacy import PrivacyMode, Sensitivity

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)


def make_film(
    name: str = "Phim thử",
    *,
    format: FilmFormat = FilmFormat.SERIES,
    style: FilmStyle = FilmStyle.LIVE_ACTION,
    cast_text: str = "",
    work: WorkData | None = None,
    nsfw: bool = False,
    override: Sensitivity | None = None,
    at: datetime = T0,
) -> Film:
    """A film created in PRIVATE mode (any sensitivity is allowed there)."""
    return services.create_film(
        mode=PrivacyMode.PRIVATE,
        now=at,
        names=[NewName(name, NameLanguage.VI)],
        format=format,
        style=style,
        cast_text=cast_text,
        work=work or WorkData(),
        nsfw=nsfw,
        sensitivity_override=override,
    )
