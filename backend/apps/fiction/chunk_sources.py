"""The story's own metadata and review for the local chunk index."""

from uuid import UUID

from apps.assistant.entry_sources import EntryText
from apps.fiction.models import Fiction
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode


def fiction_chunks(entry_id: UUID) -> EntryText | None:
    story = (
        Fiction.objects.select_related("country", "original_language").filter(pk=entry_id).first()
    )
    if story is None:
        return None
    runs = vault.list_runs(entry_id, mode=PrivacyMode.PUBLIC)
    return EntryText(
        (
            ("Định dạng", story.get_format_display()),
            *vault.work_lines(story),
            *vault.run_lines(runs),
        ),
        story.review,
    )
