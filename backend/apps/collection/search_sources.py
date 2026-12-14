"""Only a collection's own description belongs to its search document."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.collection.models import Collection

if TYPE_CHECKING:
    from apps.vault.models import Entry


def collection_text(entry: Entry) -> Iterable[str]:
    row = Collection.objects.filter(pk=entry.pk).values_list("description").first()
    return row or ()
