"""A story's own text for the search document (docs/modules/fiction.md → Reads).

Only this story's fields, never a linked record's (vault search sources contract).
"""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.fiction.models import Fiction

if TYPE_CHECKING:
    from apps.vault.models import Entry


def fiction_text(entry: Entry) -> Iterable[str]:
    row = Fiction.objects.filter(pk=entry.pk).values_list("creators_text", "review").first()
    return row or ()
