"""The film's own metadata and review for the local chunk index."""

from uuid import UUID

from apps.assistant.entry_sources import EntryText
from apps.film.models import Film
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode


def film_chunks(entry_id: UUID) -> EntryText | None:
    film = Film.objects.select_related("country", "original_language").filter(pk=entry_id).first()
    if film is None:
        return None
    runs = vault.list_runs(entry_id, mode=PrivacyMode.PUBLIC)
    return EntryText(
        (
            ("Định dạng", film.get_format_display()),
            ("Hình thức", film.get_style_display()),
            *vault.work_lines(film),
            *vault.run_lines(runs),
        ),
        film.review,
    )
