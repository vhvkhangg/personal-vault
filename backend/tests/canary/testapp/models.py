from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id


class CanaryNote(Entry):
    title = models.CharField(max_length=200)
    body = models.TextField(blank=True)


class CanaryLine(models.Model):
    """A child record that lives inside one note (like a ledger line)."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(CanaryNote, on_delete=models.CASCADE, related_name="lines")
    text = models.CharField(max_length=200)

    def __str__(self) -> str:
        return str(self.id)
