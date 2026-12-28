"""The story's own metadata, runs, marked chapter notes and review for the local chunk index."""

from uuid import UUID

from apps.assistant.entry_sources import EntryText
from apps.fiction.models import Chapter, Fiction
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode
from shared.work_place import place_order, show_place


def _marked_chapter_lines(entry_id: UUID) -> list[tuple[str, str]]:
    chapters = sorted(
        Chapter.objects.filter(story_id=entry_id, marked=True).exclude(note=""),
        key=lambda chapter: place_order(chapter.place),
    )
    lines: list[tuple[str, str]] = []
    for chapter in chapters:
        place = show_place(chapter.place)
        label = f"{place} · {chapter.title}" if chapter.title else place
        lines.append((label, chapter.note))
    return lines


def fiction_chunks(entry_id: UUID) -> EntryText | None:
    story = (
        Fiction.objects.select_related("country", "original_language").filter(pk=entry_id).first()
    )
    if story is None:
        return None
    runs = vault.list_runs(entry_id, mode=PrivacyMode.PUBLIC)
    arcs = vault.list_arcs(entry_id, mode=PrivacyMode.PUBLIC)
    return EntryText(
        (
            ("Định dạng", story.get_format_display()),
            *vault.work_lines(story),
            *vault.run_lines(runs),
            *_marked_chapter_lines(entry_id),
        ),
        story.review,
        tuple(vault.work_sections(story, arcs)),
    )
