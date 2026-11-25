"""The single account of this vault (ADR-0002, docs/modules/users.md).

Machine-local: these rows are never synced, so they are not vault entries.
"""

from django.contrib.auth.models import AbstractUser
from django.db import models

from shared.ids import new_id


class User(AbstractUser):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    # Always true and unique, so the database holds at most one account (owner decision).
    is_owner = models.BooleanField(default=True, editable=False)
    failed_logins = models.PositiveSmallIntegerField(default=0, editable=False)
    locked_until = models.DateTimeField(null=True, blank=True, editable=False)
    # The 6-digit PIN that unlocks PRIVATE mode, hashed like a password (Argon2).
    pin_hash = models.CharField(max_length=256, blank=True, editable=False)
    failed_pins = models.PositiveSmallIntegerField(default=0, editable=False)
    pin_locked_until = models.DateTimeField(null=True, blank=True, editable=False)

    class Meta(AbstractUser.Meta):
        constraints = [
            models.UniqueConstraint(fields=["is_owner"], name="users_single_account"),
            models.CheckConstraint(condition=models.Q(is_owner=True), name="users_is_owner_true"),
        ]

    def __str__(self) -> str:
        # The id, not the username: admin stores str(obj) in its action log.
        return str(self.pk)
