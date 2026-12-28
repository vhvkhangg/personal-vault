"""The shared base table of every main record (ADR-0004, docs/modules/vault.md).

Child models inherit `Entry` (multi-table inheritance) and their create service sets
`kind`. `deleted_at` marks an entry in the trash (slice 6).
"""

from collections.abc import Mapping
from typing import Any, ClassVar

from django.core.validators import MaxValueValidator, MinValueValidator
from django.db import models
from django.utils import timezone

from shared.ids import new_id
from shared.partial_date import PartialDateField
from shared.work_place import (
    PLACE_NUMBER_MAX,
    PLACE_NUMBER_MIN,
    RangeEnd,
    WorkRange,
    clean_place_number,
)

RATING_MIN = 1
RATING_MAX = 10

RATING_MESSAGE = "Điểm là số nguyên từ 1 đến 10, hoặc để trống."
DUPLICATE_NAME_MESSAGE = "Mục này đã có tên đó (không phân biệt chữ hoa, chữ thường và dấu câu)."
WORK_YEAR_MESSAGE = "Năm phải từ 1000 đến 2100, hoặc để trống."
WORK_SUMMARY_HELP = "Cả câu chuyện, kể cả kết."
WORK_IDEAS_HELP = "Ví dụ: cách dựng thế giới, nhân vật, xung đột, bất ngờ."
RUN_DATE_HELP = "Ví dụ: 12/05/2019, 05/2019 hoặc 2019. Để trống nếu không nhớ."
SECOND_OPEN_RUN_MESSAGE = (
    "Truyện này đang có một lần đọc chưa xong. Ghi kết quả cho lần đó trước rồi thêm lần mới."
)
OPEN_RUN_HAS_END_MESSAGE = (
    "Lần đang đọc thì chưa có ngày kết thúc. Xóa ngày kết thúc, hoặc đổi kết quả thành đã "
    "đọc hay bỏ dở."
)


class Entry(models.Model):
    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    # "<app_label>.<model>" of the child.
    kind = models.CharField(max_length=100, db_index=True, default="", editable=False)
    # The only thing that hides an entry (docs/privacy.md → The rule).
    nsfw = models.BooleanField(
        verbose_name="NSFW",
        help_text="Bật: mục này bị ẩn, chỉ thấy sau khi nhập PIN.",
        default=False,
    )
    rating = models.PositiveSmallIntegerField(
        verbose_name="điểm", help_text="Từ 1 đến 10; để trống nếu chưa chấm.", null=True, blank=True
    )
    favorite = models.BooleanField(verbose_name="yêu thích", default=False)
    # Sync revision: a new UUIDv7 on every write (docs/sync-backup.md).
    rev = models.UUIDField(default=new_id, editable=False)
    created_at = models.DateTimeField("tạo lúc", default=timezone.now, editable=False)
    updated_at = models.DateTimeField(verbose_name="sửa lần cuối", default=timezone.now)
    # null = live; set = in the trash (docs/modules/vault.md → Slice 6).
    deleted_at = models.DateTimeField(
        "vào thùng rác lúc", null=True, blank=True, db_index=True, editable=False
    )

    class Meta:
        verbose_name = "mục"
        verbose_name_plural = "mục"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(rating__isnull=True)
                | models.Q(rating__gte=RATING_MIN, rating__lte=RATING_MAX),
                name="vault_entry_rating_range",
                violation_error_message=RATING_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        # The id only: titles must never reach logs (hard rule 2).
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

    A child record: it is hidden with its entry. `normalized` is what matching
    uses; `vault.services` adds a name's FTS5 rows and a database trigger removes them.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(
        Entry, on_delete=models.CASCADE, related_name="names", verbose_name="mục"
    )
    text = models.CharField(
        verbose_name="tên", help_text="Ví dụ: Hành trình phương Bắc.", max_length=NAME_MAX_LENGTH
    )
    language = models.CharField(verbose_name="ngôn ngữ", max_length=5, choices=NameLanguage.choices)
    normalized = models.CharField(max_length=NAME_MAX_LENGTH, db_index=True, editable=False)
    is_primary = models.BooleanField(verbose_name="tên chính", default=False)

    class Meta:
        verbose_name = "tên của mục"
        verbose_name_plural = "tên của mục"
        constraints = [
            models.UniqueConstraint(
                fields=["entry"],
                condition=models.Q(is_primary=True),
                name="vault_entryname_one_primary",
                violation_error_message="Mỗi mục chỉ có một tên chính.",
            ),
            models.UniqueConstraint(
                fields=["entry", "normalized"],
                name="vault_entryname_unique_per_entry",
                violation_error_message=DUPLICATE_NAME_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)


TAG_NAME_MAX_LENGTH = 100


class TagGroup(models.Model):
    """A family of tags (Kết thúc, Cặp đôi…). PUBLIC mode leaves out one whose every tag
    it leaves out (`selectors.tags`)."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(
        verbose_name="tên", help_text="Ví dụ: Kết thúc.", max_length=TAG_NAME_MAX_LENGTH
    )
    normalized = models.CharField(max_length=TAG_NAME_MAX_LENGTH, unique=True, editable=False)
    # At most one tag of this group per entry (an ending is HE or BE, not both).
    single_choice = models.BooleanField(
        verbose_name="chỉ chọn một",
        help_text="Bật: mỗi mục chỉ mang một tag của nhóm, ví dụ Kết thúc: HE hoặc BE.",
        default=False,
    )
    position = models.PositiveSmallIntegerField(
        verbose_name="thứ tự", help_text="Số nhỏ đứng trước, ví dụ: 0.", default=0
    )
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "nhóm tag"
        verbose_name_plural = "nhóm tag"
        ordering = ["position", "name"]

    def __str__(self) -> str:
        # The id: the admin history log stores str(obj), and a name could outlive a
        # deleted group there. Admin shows names through its own labels (admin.py).
        return str(self.id)


class Tag(models.Model):
    """A label the owner puts on entries. PUBLIC mode leaves out a tag that sits only on
    NSFW entries (docs/privacy.md → The rule)."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    group = models.ForeignKey(
        TagGroup, on_delete=models.PROTECT, related_name="tags", verbose_name="nhóm"
    )
    name = models.CharField(
        verbose_name="tên", help_text="Ví dụ: HE.", max_length=TAG_NAME_MAX_LENGTH
    )
    normalized = models.CharField(max_length=TAG_NAME_MAX_LENGTH, editable=False)
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "tag"
        verbose_name_plural = "tag"
        constraints = [
            models.UniqueConstraint(
                fields=["group", "normalized"],
                name="vault_tag_unique_per_group",
                violation_error_message="Nhóm này đã có tag tên này.",
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)  # see TagGroup.__str__


class EntryTag(models.Model):
    """A tag on an entry: a child record of the entry."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(
        Entry, on_delete=models.CASCADE, related_name="tag_links", verbose_name="mục"
    )
    tag = models.ForeignKey(
        Tag, on_delete=models.CASCADE, related_name="entry_tags", verbose_name="tag"
    )

    class Meta:
        verbose_name = "tag của mục"
        verbose_name_plural = "tag của mục"
        constraints = [
            models.UniqueConstraint(
                fields=["entry", "tag"],
                name="vault_entrytag_unique",
                violation_error_message="Mục này đã mang tag này.",
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)


# --- reference data (docs/modules/vault.md → Slice 8) ---------------------------------

REFERENCE_NAME_MAX_LENGTH = 100


class ReferenceItem(models.Model):
    """A row of a public standard list (ISO), loaded from `reference_data.json`.

    Not an entry: it holds no owner data and is never hidden. The owner may rename
    it and mark it common; the code and the standard's other facts are read-only.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)
    name_vi = models.CharField(
        verbose_name="tên tiếng Việt",
        help_text="Ví dụ: Việt Nam.",
        max_length=REFERENCE_NAME_MAX_LENGTH,
    )
    name_en = models.CharField(
        verbose_name="tên tiếng Anh",
        help_text="Ví dụ: Vietnam.",
        max_length=REFERENCE_NAME_MAX_LENGTH,
    )
    # Shown first in pickers ("thường dùng").
    common = models.BooleanField(
        verbose_name="thường dùng", help_text="Bật: đứng đầu danh sách chọn.", default=False
    )

    class Meta:
        abstract = True

    def __str__(self) -> str:
        return self.name_vi  # public data: the admin history may show the name


class Country(ReferenceItem):
    code = models.CharField(
        verbose_name="mã", max_length=2, unique=True, editable=False
    )  # ISO 3166-1 alpha-2
    alpha3 = models.CharField(verbose_name="mã 3 chữ", max_length=3, unique=True, editable=False)

    class Meta:
        verbose_name = "quốc gia"
        verbose_name_plural = "quốc gia"


class Language(ReferenceItem):
    name_vi = models.CharField(
        verbose_name="tên tiếng Việt",
        help_text="Ví dụ: Tiếng Việt.",
        max_length=REFERENCE_NAME_MAX_LENGTH,
    )
    name_en = models.CharField(
        verbose_name="tên tiếng Anh",
        help_text="Ví dụ: Vietnamese.",
        max_length=REFERENCE_NAME_MAX_LENGTH,
    )
    code = models.CharField(
        verbose_name="mã", max_length=3, unique=True, editable=False
    )  # ISO 639-1

    class Meta:
        verbose_name = "ngôn ngữ"
        verbose_name_plural = "ngôn ngữ"


class Currency(ReferenceItem):
    name_vi = models.CharField(
        verbose_name="tên tiếng Việt",
        help_text="Ví dụ: Đồng Việt Nam.",
        max_length=REFERENCE_NAME_MAX_LENGTH,
    )
    name_en = models.CharField(
        verbose_name="tên tiếng Anh",
        help_text="Ví dụ: Vietnamese dong.",
        max_length=REFERENCE_NAME_MAX_LENGTH,
    )
    code = models.CharField(
        verbose_name="mã", max_length=3, unique=True, editable=False
    )  # ISO 4217
    symbol = models.CharField(verbose_name="ký hiệu", max_length=10, editable=False)
    # Decimal places of an amount (VND 0, USD 2, KWD 3): finance stores amounts with it.
    minor_units = models.PositiveSmallIntegerField(
        verbose_name="số chữ số thập phân", editable=False
    )

    class Meta:
        verbose_name = "tiền tệ"
        verbose_name_plural = "tiền tệ"


# --- the base of fiction and film (docs/modules/vault.md → Phase 3 — Work) ------------

WORK_YEAR_MIN, WORK_YEAR_MAX = 1000, 2100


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
    "status", "release_status", "year", "country", "original_language",
    "review", "summary", "ideas",
)  # fmt: skip


class Work(models.Model):
    """What a story and a film share. Abstract: `Fiction(Entry, Work)`, `Film(Entry, Work)`
    each keep it in their own table. Rules live in `vault.services.works` (Template
    Method): a subclass may add rules, never drop one (coding-principles → Liskov)."""

    keeps_runs: ClassVar[bool] = False
    group_word: ClassVar[str] = ""
    part_word: ClassVar[str] = ""

    # "+": no reverse relation from a country to every work; lists come from selectors.
    country = models.ForeignKey(
        Country,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="quốc gia",
    )
    original_language = models.ForeignKey(
        Language,
        null=True,
        blank=True,
        on_delete=models.PROTECT,
        related_name="+",
        verbose_name="ngôn ngữ gốc",
    )
    year = models.PositiveSmallIntegerField(
        verbose_name="năm",
        help_text="Năm ra mắt, ví dụ: 2019.",
        null=True,
        blank=True,
        validators=[
            MinValueValidator(WORK_YEAR_MIN, message=WORK_YEAR_MESSAGE),
            MaxValueValidator(WORK_YEAR_MAX, message=WORK_YEAR_MESSAGE),
        ],
    )
    # "" = not set.
    release_status = models.CharField(
        verbose_name="trạng thái phát hành",
        max_length=20,
        choices=ReleaseStatus.choices,
        blank=True,
        default="",
    )
    status = models.CharField(
        verbose_name="trạng thái",
        max_length=20,
        choices=ProgressStatus.choices,
        blank=True,
        default="",
    )
    review = models.TextField(
        verbose_name="nhận xét",
        help_text="Ví dụ: Cốt truyện chậm nhưng nhân vật thú vị.",
        blank=True,
        default="",
    )
    summary = models.TextField(
        verbose_name="tóm tắt",
        help_text=WORK_SUMMARY_HELP,
        blank=True,
        default="",
    )
    ideas = models.TextField(
        verbose_name="ý tưởng để học",
        help_text=WORK_IDEAS_HELP,
        blank=True,
        default="",
    )

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(year__isnull=True)
                | models.Q(year__gte=WORK_YEAR_MIN, year__lte=WORK_YEAR_MAX),
                name="%(app_label)s_%(class)s_year_range",
                violation_error_message=WORK_YEAR_MESSAGE,
            ),
        ]


class RunStatus(models.TextChoices):
    """The result of one reading run (same values as `ProgressStatus`)."""

    IN_PROGRESS = "in_progress", "Đang đọc"
    DONE = "done", "Đã đọc"
    DROPPED = "dropped", "Bỏ dở"


class WorkRun(models.Model):
    """One reading of a story (docs/modules/vault.md → Reading runs). A child record of its
    entry, hidden with it."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    entry = models.ForeignKey(
        Entry, on_delete=models.CASCADE, related_name="runs", verbose_name="mục"
    )
    status = models.CharField(verbose_name="kết quả", max_length=20, choices=RunStatus.choices)
    started_on = PartialDateField(verbose_name="bắt đầu", help_text=RUN_DATE_HELP)
    ended_on = PartialDateField(verbose_name="kết thúc", help_text=RUN_DATE_HELP)
    note = models.TextField(
        verbose_name="ghi chú",
        help_text="Ví dụ: Đọc bản dịch cũ.",
        blank=True,
        default="",
    )

    class Meta:
        verbose_name = "lần đọc"
        verbose_name_plural = "lần đọc"
        # Only for the conflict and old version pages (`sync.comparison.in_own_order`), so runs
        # sort by date there instead of by rendered text; readers use `in_run_order`.
        ordering = ["started_on", "ended_on", "id"]
        constraints = [
            models.UniqueConstraint(
                fields=["entry"],
                condition=models.Q(status=RunStatus.IN_PROGRESS),
                name="vault_workrun_one_open",
                violation_error_message=SECOND_OPEN_RUN_MESSAGE,
            ),
            models.CheckConstraint(
                condition=~models.Q(status=RunStatus.IN_PROGRESS) | models.Q(ended_on=""),
                name="vault_workrun_open_has_no_end",
                violation_error_message=OPEN_RUN_HAS_END_MESSAGE,
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)


# --- pieces that belong to one entry (docs/modules/work-parts.md → Data) ---------------

PART_TITLE_MAX_LENGTH = 200
PART_TITLE_MESSAGE = "Tên tối đa 200 ký tự."
PART_NOTE_NEEDS_MARK_MESSAGE = "Mục này đang có ghi chú. Xóa ghi chú trước rồi bỏ tick."

ARC_NAME_MAX_LENGTH = 200
ARC_NAME_HELP = "Một sự kiện hoặc một chặng, ví dụ: Đại hội tông môn."
ARC_NAME_MESSAGE = "Tên giai đoạn cần có chữ hoặc số, tối đa 200 ký tự."
DUPLICATE_ARC_MESSAGE = "Đã có giai đoạn tên này."
ARC_RANGE_CONSTRAINT_MESSAGE = (
    "Khoảng của giai đoạn cần ghi cả Từ và Đến, cùng một kiểu, và chỗ đầu không sau chỗ cuối."
)


class EntryPiece(models.Model):
    """A synced record of its own that belongs to one entry (chapters, episodes, stages).

    Carries its own `rev` so edits travel without stamping the owning entry; writes and
    sync rebuild the owning entry's search document and assistant chunks.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        abstract = True

    def __str__(self) -> str:
        return str(self.id)

    @classmethod
    def place_from_row(cls, row: Mapping[str, Any]) -> str:
        """How this piece names its place from a synced row dict (for 'Bản cũ')."""
        return ""


class WorkPart(EntryPiece):
    """What a story chapter and a film episode share (Pattern: Template Method, as `Work`)."""

    title = models.CharField(
        verbose_name="tên",
        max_length=PART_TITLE_MAX_LENGTH,
        blank=True,
        default="",
    )
    marked = models.BooleanField(verbose_name="có đoạn hay", default=False)
    note = models.TextField(verbose_name="ghi chú", blank=True, default="")
    summary = models.TextField(verbose_name="tóm tắt", blank=True, default="")

    class Meta:
        abstract = True
        constraints = [
            models.CheckConstraint(
                condition=models.Q(marked=True) | models.Q(note=""),
                name="%(app_label)s_%(class)s_note_needs_mark",
                violation_error_message=PART_NOTE_NEEDS_MARK_MESSAGE,
            ),
        ]


_ARC_NO_RANGE = models.Q(first_group=0, first__isnull=True, last_group=0, last__isnull=True)
_ARC_WHOLE_GROUPS = models.Q(
    first_group__gte=1,
    first__isnull=True,
    last_group__gte=models.F("first_group"),
    last__isnull=True,
)
_ARC_NUMBERED = models.Q(
    first_group__gte=0,
    last_group__gte=0,
    first__isnull=False,
    last__isnull=False,
    first__gte=PLACE_NUMBER_MIN,
    first__lte=PLACE_NUMBER_MAX,
    last__gte=PLACE_NUMBER_MIN,
    last__lte=PLACE_NUMBER_MAX,
) & (
    models.Q(first_group__lt=models.F("last_group"))
    | models.Q(first_group=models.F("last_group"), first__lte=models.F("last"))
)


class WorkArc(EntryPiece):
    """One named stage of a story or film (docs/modules/work-parts.md → Data).

    A synced record of its own: editing one never stamps its work, and writes rebuild
    the work's search document and assistant chunks.
    """

    entry = models.ForeignKey(
        Entry, on_delete=models.CASCADE, related_name="arcs", verbose_name="tác phẩm"
    )
    name = models.CharField(
        verbose_name="tên giai đoạn",
        help_text=ARC_NAME_HELP,
        max_length=ARC_NAME_MAX_LENGTH,
    )
    normalized = models.CharField(max_length=ARC_NAME_MAX_LENGTH, editable=False)
    first_group = models.PositiveSmallIntegerField(verbose_name="từ quyển / mùa", default=0)
    first = models.DecimalField(
        verbose_name="từ số",
        max_digits=7,
        decimal_places=2,
        null=True,
        blank=True,
    )
    last_group = models.PositiveSmallIntegerField(verbose_name="đến quyển / mùa", default=0)
    last = models.DecimalField(
        verbose_name="đến số",
        max_digits=7,
        decimal_places=2,
        null=True,
        blank=True,
    )
    summary = models.TextField(verbose_name="tóm tắt", blank=True, default="")

    class Meta:
        verbose_name = "giai đoạn"
        verbose_name_plural = "giai đoạn"
        constraints = [
            models.UniqueConstraint(
                fields=["entry", "normalized"],
                name="vault_workarc_unique_name",
                violation_error_message=DUPLICATE_ARC_MESSAGE,
            ),
            models.CheckConstraint(
                condition=_ARC_NO_RANGE | _ARC_WHOLE_GROUPS | _ARC_NUMBERED,
                name="vault_workarc_valid_range",
                violation_error_message=ARC_RANGE_CONSTRAINT_MESSAGE,
            ),
        ]

    @property
    def work_range(self) -> WorkRange | None:
        if self.first_group == 0 and self.first is None:
            return None
        return WorkRange(
            RangeEnd(
                None if self.first_group == 0 else self.first_group,
                None if self.first is None else clean_place_number(self.first),
            ),
            RangeEnd(
                None if self.last_group == 0 else self.last_group,
                None if self.last is None else clean_place_number(self.last),
            ),
        )

    @classmethod
    def place_from_row(cls, row: Mapping[str, Any]) -> str:
        return str(row.get("name") or "")


# --- the outbox (docs/modules/sync.md → Slice 1) ----------------------------------------

ENTRY_ENTITY = "vault.entry"  # every entry kind is one record type for sync
TAG_ENTITY = "vault.tag"
TAG_GROUP_ENTITY = "vault.taggroup"


class SyncOperation(models.TextChoices):
    UPSERT = "upsert", "tạo / sửa"  # created or changed: the record's state travels
    TOMBSTONE = "tombstone", "xóa hẳn"  # deleted for good


class SyncChange(models.Model):
    """Hộp thư đi: one write to one synced record, waiting to be sent (slice 3).

    Ids and revs only, never a field value, so it can say nothing about an NSFW record
    beyond its id. Written in the writer's transaction; only delivery fields can change.
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)  # the order
    entity = models.CharField(
        verbose_name="loại bản ghi", max_length=50
    )  # "vault.entry", "vault.tag", "people.credit"…
    entity_id = models.UUIDField(verbose_name="ID bản ghi", db_index=True)
    base_rev = models.UUIDField(
        verbose_name="phiên bản trước", null=True, blank=True
    )  # null: a new record
    rev = models.UUIDField(verbose_name="phiên bản")
    operation = models.CharField(
        verbose_name="thay đổi", max_length=10, choices=SyncOperation.choices
    )
    created_at = models.DateTimeField(verbose_name="lúc tạo", default=timezone.now)
    sent_at = models.DateTimeField(verbose_name="lúc gửi", null=True, blank=True)
    bundle = models.PositiveIntegerField(
        verbose_name="gói số", null=True, blank=True, db_index=True
    )
    took = models.JSONField(verbose_name="thứ bị xóa theo", null=True, blank=True)

    class Meta:
        ordering = ["id"]
        verbose_name = "thay đổi chờ đồng bộ"
        verbose_name_plural = "thay đổi chờ đồng bộ"

    def __str__(self) -> str:
        return str(self.id)
