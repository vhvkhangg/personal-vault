"""The film's own metadata, marked episode notes and review for the local chunk index."""

from uuid import UUID

from apps.assistant.entry_sources import EntryText
from apps.film.models import Episode, Film
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode
from shared.work_place import show_episode


def _marked_episode_lines(entry_id: UUID) -> list[tuple[str, str]]:
    episodes = (
        Episode.objects.filter(film_id=entry_id, marked=True)
        .exclude(note="")
        .order_by("season", "number")
    )
    lines: list[tuple[str, str]] = []
    for episode in episodes:
        place = show_episode(episode.season, episode.number)
        label = f"{place} · {episode.title}" if episode.title else place
        lines.append((label, episode.note))
    return lines


def film_chunks(entry_id: UUID) -> EntryText | None:
    film = Film.objects.select_related("country", "original_language").filter(pk=entry_id).first()
    if film is None:
        return None
    arcs = vault.list_arcs(entry_id, mode=PrivacyMode.PUBLIC)
    return EntryText(
        (
            ("Định dạng", film.get_format_display()),
            ("Hình thức", film.get_style_display()),
            *vault.work_lines(film),
            *_marked_episode_lines(entry_id),
        ),
        film.review,
        tuple(vault.work_sections(film, arcs)),
    )
