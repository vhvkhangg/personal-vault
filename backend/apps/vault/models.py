"""The shared base table of every main record (ADR-0004, docs/modules/vault.md).

Child models inherit `Entry` (multi-table inheritance) and their create service sets
`kind`. Trash (`deleted_at`) arrives in slice 6.
"""

from django.db import models
from django.utils import timezone

from shared.ids import new_id
from shared.privacy import Sensitivity

SENSITIVITY_CHOICES = [(level.value, level.value) for level in Sensitivity]
RATING_MIN = 1
RATING_MAX = 10


class Entry(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    # "<app_label>.<model>" of the child; an unregistered kind is PRIVATE.
    kind = models.CharField(max_length=100, db_index=True, default="", editable=False)
    # null = "use the module default"; the check constraint below rules out "".
    sensitivity_override = models.CharField(  # noqa: DJ001
        max_length=7, choices=SENSITIVITY_CHOICES, null=True, blank=True
    )
    nsfw = models.BooleanField(default=False)
    rating = models.PositiveSmallIntegerField(null=True, blank=True)
    favorite = models.BooleanField(default=False)
    # Sync revision: a new UUIDv7 on every write (docs/sync-backup.md).
    rev = models.UUIDField(default=new_id, editable=False)
    created_at = models.DateTimeField(default=timezone.now, editable=False)
    updated_at = models.DateTimeField(default=timezone.now)

    class Meta:
        verbose_name = "entry"
        verbose_name_plural = "entries"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rating__isnull=True)
                | models.Q(rating__gte=RATING_MIN, rating__lte=RATING_MAX),
                name="vault_entry_rating_range",
            ),
            models.CheckConstraint(
                condition=models.Q(sensitivity_override__isnull=True)
                | models.Q(sensitivity_override__in=[level.value for level in Sensitivity]),
                name="vault_entry_sensitivity_valid",
            ),
        ]

    def __str__(self) -> str:
        # The id only: titles of PRIVATE records must never reach logs (hard rule 2).
        return str(self.id)

    @classmethod
    def entry_kind(cls) -> str:
        """The `kind` value for rows of this (child) model."""
        return f"{cls._meta.app_label}.{cls._meta.model_name}"


class NameLanguage(models.TextChoices):
    VI = "vi", "Tiếng Việt"
    ZH = "zh", "Tiếng Trung"
    EN = "en", "Tiếng Anh"
    JA = "ja", "Tiếng Nhật"
    KO = "ko", "Tiếng Hàn"
    OTHER = "other", "Khác"


NAME_MAX_LENGTH = 500


class EntryName(models.Model):
    """A name of an entry: the main one, other languages, aliases (docs/modules/vault.md).

    A child record: it follows its entry's sensitivity. `normalized` is what matching
    uses; `vault.services` adds a name's FTS5 rows and a database trigger removes them.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="names")
    text = models.CharField(max_length=NAME_MAX_LENGTH)
    language = models.CharField(max_length=5, choices=NameLanguage.choices)
    normalized = models.CharField(max_length=NAME_MAX_LENGTH, db_index=True, editable=False)
    is_primary = models.BooleanField(default=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["entry"],
                condition=models.Q(is_primary=True),
                name="vault_entryname_one_primary",
            ),
            models.UniqueConstraint(
                fields=["entry", "normalized"], name="vault_entryname_unique_per_entry"
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)
