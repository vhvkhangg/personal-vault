"""A person's own text for the search document (docs/modules/people.md → Reads): the
note. Names are searched by vault; a linked person's text is never added (vault search
sources contract)."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.people.models import Person

if TYPE_CHECKING:
    from apps.vault.models import Entry


def person_text(entry: Entry) -> Iterable[str]:
    row = Person.objects.filter(pk=entry.pk).values_list("note", flat=True).first()
    return () if row is None else (row,)
