"""The canary app's search source: a note's body, as a module would register its text."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from tests.canary.testapp.models import CanaryNote

if TYPE_CHECKING:
    from apps.vault.models import Entry


def note_body(entry: Entry) -> Iterable[str]:
    return CanaryNote.objects.filter(pk=entry.pk).values_list("body", flat=True)
