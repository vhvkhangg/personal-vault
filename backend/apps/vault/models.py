"""The shared base table of every main record (ADR-0004, docs/data-model.md).

Phase 1 holds only the identity and timestamps; Phase 2 adds sensitivity, tags, names,
trash and the sync revision.
"""

from django.db import models
from django.utils import timezone

from shared.ids import new_id


class Entry(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "entry"
        verbose_name_plural = "entries"

    def __str__(self) -> str:
        # The id only: titles of PRIVATE records must never reach logs (hard rule 2).
        return str(self.id)
