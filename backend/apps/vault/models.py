"""The shared base table of every main record (ADR-0004, docs/modules/vault.md).

Child models inherit `Entry` (multi-table inheritance) and their create service sets
`kind`. `deleted_at` marks an entry in the trash (slice 6).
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
    # null = live; set = in the trash (docs/modules/vault.md → Slice 6).
    deleted_at = models.DateTimeField(null=True, blank=True, db_index=True, editable=False)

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


TAG_NAME_MAX_LENGTH = 100


class TagGroup(models.Model):
    """A family of tags (Kết thúc, Cặp đôi…). Groups are structure, always listed."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(max_length=TAG_NAME_MAX_LENGTH)
    normalized = models.CharField(max_length=TAG_NAME_MAX_LENGTH, unique=True, editable=False)
    # At most one tag of this group per entry (an ending is HE or BE, not both).
    single_choice = models.BooleanField(default=False)
    position = models.PositiveSmallIntegerField(default=0)
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        ordering = ["position", "name"]

    def __str__(self) -> str:
        # The id: the admin history log stores str(obj), and a name could outlive a
        # deleted group there. Admin shows names through its own labels (admin.py).
        return str(self.id)


class Tag(models.Model):
    """A label the owner puts on entries. Its name may itself be private, so PUBLIC mode
    lists a tag only when a visible entry has it (docs/modules/vault.md → Slice 5)."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    group = models.ForeignKey(TagGroup, on_delete=models.PROTECT, related_name="tags")
    name = models.CharField(max_length=TAG_NAME_MAX_LENGTH)
    normalized = models.CharField(max_length=TAG_NAME_MAX_LENGTH, editable=False)
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["group", "normalized"], name="vault_tag_unique_per_group"
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)  # see TagGroup.__str__


class EntryTag(models.Model):
    """A tag on an entry: a child record of the entry."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(Entry, on_delete=models.CASCADE, related_name="tag_links")
    tag = models.ForeignKey(Tag, on_delete=models.CASCADE, related_name="entry_tags")

    class Meta:
        constraints = [
            models.UniqueConstraint(fields=["entry", "tag"], name="vault_entrytag_unique"),
        ]

    def __str__(self) -> str:
        return str(self.id)


# --- reference data (docs/modules/vault.md → Slice 8) ---------------------------------

REFERENCE_NAME_MAX_LENGTH = 100


class ReferenceItem(models.Model):
    """A row of a public standard list (ISO), loaded from `reference_data.json`.

    Not an entry: it holds no owner data, so it has no sensitivity. The owner may rename
    it and mark it common; the code and the standard's other facts are read-only.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)
    name_vi = models.CharField(max_length=REFERENCE_NAME_MAX_LENGTH)
    name_en = models.CharField(max_length=REFERENCE_NAME_MAX_LENGTH)
    # Shown first in pickers ("thường dùng").
    common = models.BooleanField(default=False)

    class Meta:
        abstract = True

    def __str__(self) -> str:
        return self.name_vi  # public data: the admin history may show the name


class Country(ReferenceItem):
    code = models.CharField(max_length=2, unique=True, editable=False)  # ISO 3166-1 alpha-2
    alpha3 = models.CharField(max_length=3, unique=True, editable=False)

    class Meta:
        verbose_name_plural = "countries"


class Language(ReferenceItem):
    code = models.CharField(max_length=3, unique=True, editable=False)  # ISO 639-1


class Currency(ReferenceItem):
    code = models.CharField(max_length=3, unique=True, editable=False)  # ISO 4217
    symbol = models.CharField(max_length=10, editable=False)
    # Decimal places of an amount (VND 0, USD 2, KWD 3): finance stores amounts with it.
    minor_units = models.PositiveSmallIntegerField(editable=False)

    class Meta:
        verbose_name_plural = "currencies"


# --- the base of fiction and film (docs/modules/vault.md → Phase 3 — Work) ------------

WORK_YEAR_MIN, WORK_YEAR_MAX = 1000, 2100
WORK_PROGRESS_MAX_LENGTH = 50


class ReleaseStatus(models.TextChoices):
    UPCOMING = "upcoming", "Sắp ra"
    ONGOING = "ongoing", "Đang ra"
    COMPLETED = "completed", "Hoàn thành"
    HIATUS = "hiatus", "Tạm ngưng"
    CANCELLED = "cancelled", "Ngừng hẳn"


class ProgressStatus(models.TextChoices):
    """The owner's own progress; a story reads "đọc", a film "xem" (same stored values)."""

    PLANNED = "planned", "Muốn đọc/xem"
    IN_PROGRESS = "in_progress", "Đang đọc/xem"
    DONE = "done", "Đã đọc/xem"
    ON_HOLD = "on_hold", "Tạm dừng"
    DROPPED = "dropped", "Bỏ dở"


# The shared fields of a work, in the order forms show them; also the keys a
# change may use (`services.works.WORK_FIELDS`). Reference fields take ids.
WORK_FIELD_ORDER = (
    "status", "progress", "release_status", "year", "country", "original_language",
    "review",
)  # fmt: skip


class Work(models.Model):
    """What a story and a film share. Abstract: `Fiction(Entry, Work)`, `Film(Entry, Work)`
    each keep it in their own table. Rules live in `vault.services.works` (Template
    Method): a subclass may add rules, never drop one (coding-principles → Liskov)."""

    # "+": no reverse relation from a country to every work; lists come from selectors.
    country = models.ForeignKey(
        Country, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    original_language = models.ForeignKey(
        Language, null=True, blank=True, on_delete=models.PROTECT, related_name="+"
    )
    year = models.PositiveSmallIntegerField(null=True, blank=True)
    # "" = not set.
    release_status = models.CharField(
        max_length=20, choices=ReleaseStatus.choices, blank=True, default=""
    )
    status = models.CharField(max_length=20, choices=ProgressStatus.choices, blank=True, default="")
    progress = models.CharField(max_length=WORK_PROGRESS_MAX_LENGTH, blank=True, default="")
    review = models.TextField(blank=True, default="")

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(year__isnull=True)
                | models.Q(year__gte=WORK_YEAR_MIN, year__lte=WORK_YEAR_MAX),
                name="%(app_label)s_%(class)s_year_range",
            ),
        ]


# --- the outbox (docs/modules/sync.md → Slice 1) ----------------------------------------

ENTRY_ENTITY = "vault.entry"  # every entry kind is one record type for sync


class SyncOperation(models.TextChoices):
    UPSERT = "upsert"  # created or changed: the record's state travels
    TOMBSTONE = "tombstone"  # deleted for good


class SyncChange(models.Model):
    """Hộp thư đi: one write to one synced record, waiting to be sent (slice 3).

    Ids and revs only, never a field value, so it can say nothing about a PRIVATE record
    beyond its id. Written in the writer's transaction; only delivery fields can change.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)  # the order
    entity = models.CharField(max_length=50)  # "vault.entry", "vault.tag", "people.credit"…
    entity_id = models.UUIDField(db_index=True)
    base_rev = models.UUIDField(null=True, blank=True)  # null: a new record
    rev = models.UUIDField()
    operation = models.CharField(max_length=10, choices=SyncOperation.choices)
    created_at = models.DateTimeField(default=timezone.now)
    sent_at = models.DateTimeField(null=True, blank=True)
    bundle = models.PositiveIntegerField(null=True, blank=True, db_index=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "thay đổi chờ đồng bộ"
        verbose_name_plural = "thay đổi chờ đồng bộ"

    def __str__(self) -> str:
        return str(self.id)
