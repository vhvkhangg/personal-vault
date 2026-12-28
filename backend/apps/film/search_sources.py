"""A film's own text for the search document (docs/modules/film.md, work-parts.md).

Only this film's own fields and episodes, never a linked record's (vault search sources contract).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.film.models import Episode, Film

if TYPE_CHECKING:
    from apps.vault.models import Entry


def film_text(entry: Entry) -> Iterable[str]:
    texts: list[str] = []
    review = Film.objects.filter(pk=entry.pk).values_list("review", flat=True).first()
    if review:
        texts.append(review)
    for title, note, summary in Episode.objects.filter(film_id=entry.pk).values_list(
        "title", "note", "summary"
    ):
        for text in (title, note, summary):
            if text:
                texts.append(text)
    return texts
