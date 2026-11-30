"""A film's own text for the search document (docs/modules/film.md → Reads): the
review. Credits are links, not the film's text: a name is found on its person. Episode
titles are not searched (owner, 2026-11-26).

Only this film's fields, never a linked record's (vault search sources contract).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.film.models import Film

if TYPE_CHECKING:
    from apps.vault.models import Entry


def film_text(entry: Entry) -> Iterable[str]:
    row = Film.objects.filter(pk=entry.pk).values_list("review").first()
    return row or ()
