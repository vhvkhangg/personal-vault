"""This machine, for sync (docs/modules/sync.md → Slice 2). Not synced itself."""

from django.db import models

from shared.ids import new_id

MACHINE_NAME_MAX_LENGTH = 20


class Machine(models.Model):
    """This machine: its name (in the bundle file names) and the last bundle number it
    wrote (slice 3). One row; each machine has its own."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(max_length=MACHINE_NAME_MAX_LENGTH, unique=True)
    sequence = models.PositiveIntegerField(default=0, editable=False)

    class Meta:
        verbose_name = "máy này"
        verbose_name_plural = "máy này"

    def __str__(self) -> str:
        return self.name  # a machine name, chosen by the owner: no record data
