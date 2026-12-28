"""A story's own text for the search document (docs/modules/fiction.md, work-parts.md).

Only this story's own fields and chapters, never a linked record's (vault search sources contract).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.fiction.models import Chapter, Fiction

if TYPE_CHECKING:
    from apps.vault.models import Entry


def fiction_text(entry: Entry) -> Iterable[str]:
    texts: list[str] = []
    row = Fiction.objects.filter(pk=entry.pk).values_list("review", "summary", "ideas").first()
    if row is not None:
        for text in row:
            if text:
                texts.append(text)
    for title, note, summary in Chapter.objects.filter(story_id=entry.pk).values_list(
        "title", "note", "summary"
    ):
        for text in (title, note, summary):
            if text:
                texts.append(text)
    return texts
