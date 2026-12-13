"""People and the links between them (docs/modules/people.md → Slice 1)."""

from django.db import models
from django.db.models.functions import Lower

from apps.vault.models import Entry
from shared.ids import new_id

BIRTH_YEAR_MIN, BIRTH_YEAR_MAX = 1000, 2100
HEIGHT_CM_MIN, HEIGHT_CM_MAX = 50, 250
WEIGHT_KG_MIN, WEIGHT_KG_MAX = 20, 300
RELATIONSHIP_DESCRIPTION_MAX_LENGTH = 200

ONLY_ONE_ME_MESSAGE = "Đã có một “Chính tôi” (xem cả trong thùng rác)."
BIRTHDAY_MESSAGE = "Sinh nhật cần có ngày và tháng có thật."
DUPLICATE_RELATIONSHIP_MESSAGE = "Hai người này đã có mối quan hệ kiểu này."
ACCOUNT_EXISTS_MESSAGE = "Nền tảng này đã có tài khoản mang ID này."
ACCOUNT_IDENTITY_MESSAGE = (
    "Cần ít nhất một trong handle, ID, link; link bắt đầu bằng http:// hoặc https://."
)
DECISION_DATE_MESSAGE = "Ngày quyết định không được sau hôm nay."
DUPLICATE_CREDIT_MESSAGE = "Người này đã có vai trò này trong tác phẩm."


class PersonRole(models.TextChoices):
    CREATOR = "creator", "Người sáng tác"  # authors, directors, actors
    PUBLIC_FIGURE = "public_figure", "Người của công chúng"  # KOL, idols, streamers
    ACQUAINTANCE = "acquaintance", "Người quen"  # real life
    ME = "me", "Chính tôi"


# Roles PUBLIC by default (brief §6.1); "Chính tôi" may never be pinned PUBLIC.
PUBLIC_ROLES = (PersonRole.CREATOR, PersonRole.PUBLIC_FIGURE)
PINNABLE_ROLES = (PersonRole.CREATOR, PersonRole.PUBLIC_FIGURE, PersonRole.ACQUAINTANCE)


class Gender(models.TextChoices):
    MALE = "male", "Nam"
    FEMALE = "female", "Nữ"
    OTHER = "other", "Khác"


class RelationshipKind(models.TextChoices):
    FAMILY = "family", "Gia đình"
    PARTNER = "partner", "Người yêu / vợ chồng"
    FRIEND = "friend", "Bạn bè"
    COLLEAGUE = "colleague", "Đồng nghiệp"
    OTHER = "other", "Khác"


def _between(field: str, low: int, high: int) -> models.Q:
    return models.Q(**{f"{field}__isnull": True}) | models.Q(
        **{f"{field}__gte": low, f"{field}__lte": high}
    )


class Person(Entry):
    role = models.CharField(verbose_name="loại người", max_length=20, choices=PersonRole.choices)
    country = models.ForeignKey(
        "vault.Country",
        on_delete=models.PROTECT,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="quốc gia",
    )
    gender = models.CharField(
        verbose_name="giới tính", max_length=10, choices=Gender.choices, blank=True, default=""
    )
    birth_year = models.PositiveSmallIntegerField(
        verbose_name="năm sinh", help_text="Ví dụ: 1995.", null=True, blank=True
    )
    # A birthday is a month and a day, with or without the year.
    birth_month = models.PositiveSmallIntegerField(
        verbose_name="tháng sinh", help_text="Ví dụ: 2.", null=True, blank=True
    )
    birth_day = models.PositiveSmallIntegerField(
        verbose_name="ngày sinh", help_text="Sinh nhật cần cả ngày và tháng.", null=True, blank=True
    )
    height_cm = models.PositiveSmallIntegerField(
        verbose_name="chiều cao (cm)", help_text="Ví dụ: 170.", null=True, blank=True
    )
    weight_kg = models.PositiveSmallIntegerField(
        verbose_name="cân nặng (kg)", help_text="Ví dụ: 60.", null=True, blank=True
    )
    note = models.TextField(
        verbose_name="ghi chú", help_text="Ví dụ: Gặp qua nhóm đọc sách.", blank=True, default=""
    )

    class Meta:
        verbose_name = "người"
        verbose_name_plural = "người"
        constraints = [
            # One "Chính tôi"; one in the trash counts until it is purged.
            models.UniqueConstraint(
                fields=["role"],
                condition=models.Q(role="me"),
                name="people_person_one_me",
                violation_error_message=ONLY_ONE_ME_MESSAGE,
            ),
            models.CheckConstraint(
                condition=_between("birth_year", BIRTH_YEAR_MIN, BIRTH_YEAR_MAX),
                name="people_person_birth_year_range",
                violation_error_message="Năm sinh phải từ 1000 đến 2100, hoặc để trống.",
            ),
            models.CheckConstraint(
                condition=models.Q(birth_month__isnull=True, birth_day__isnull=True)
                | models.Q(
                    birth_month__gte=1, birth_month__lte=12, birth_day__gte=1, birth_day__lte=31
                ),
                name="people_person_birthday_month_and_day",
                violation_error_message=BIRTHDAY_MESSAGE,
            ),
            models.CheckConstraint(
                condition=_between("height_cm", HEIGHT_CM_MIN, HEIGHT_CM_MAX),
                name="people_person_height_range",
                violation_error_message="Chiều cao phải từ 50 đến 250 cm, hoặc để trống.",
            ),
            models.CheckConstraint(
                condition=_between("weight_kg", WEIGHT_KG_MIN, WEIGHT_KG_MAX),
                name="people_person_weight_range",
                violation_error_message="Cân nặng phải từ 20 đến 300 kg, hoặc để trống.",
            ),
        ]


class Relationship(models.Model):
    """A link between two people, with no direction: stored with the smaller id first.

    Not an entry: it has no sensitivity of its own and shows only when both people do
    (`vault.selectors.visible_links`).
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    person_a = models.ForeignKey(
        Person, on_delete=models.CASCADE, related_name="+", verbose_name="người thứ nhất"
    )
    person_b = models.ForeignKey(
        Person, on_delete=models.CASCADE, related_name="+", verbose_name="người thứ hai"
    )
    kind = models.CharField(
        verbose_name="kiểu quan hệ", max_length=20, choices=RelationshipKind.choices
    )
    in_contact = models.BooleanField(verbose_name="còn liên lạc", default=True)  # Còn liên lạc
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)
    description = models.CharField(
        verbose_name="mô tả",
        help_text="Ví dụ: anh họ, bạn đại học; tối đa 200 ký tự.",
        max_length=RELATIONSHIP_DESCRIPTION_MAX_LENGTH,
        blank=True,
        default="",
    )

    class Meta:
        verbose_name = "mối quan hệ"
        verbose_name_plural = "mối quan hệ"
        constraints = [
            models.UniqueConstraint(
                fields=["person_a", "person_b", "kind"],
                name="people_relationship_unique",
                violation_error_message=DUPLICATE_RELATIONSHIP_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(person_a__lt=models.F("person_b")),
                name="people_relationship_ordered_pair",
                violation_error_message="Mối quan hệ nối hai người khác nhau.",
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)  # the id only: names of PRIVATE people must not reach logs


PLATFORM_NAME_MAX_LENGTH = 50
HANDLE_MAX_LENGTH = 100
EXTERNAL_ID_MAX_LENGTH = 100
URL_MAX_LENGTH = 500


class Platform(models.Model):
    """A social-media platform: a list, not an entry. Seeded rows have fixed ids (both
    machines create the same rows); the owner adds more in PRIVATE mode."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    name = models.CharField(
        verbose_name="tên", help_text="Ví dụ: TikTok.", max_length=PLATFORM_NAME_MAX_LENGTH
    )
    normalized = models.CharField(max_length=PLATFORM_NAME_MAX_LENGTH, unique=True, editable=False)
    seeded = models.BooleanField(verbose_name="có sẵn", default=False, editable=False)
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "nền tảng"
        verbose_name_plural = "nền tảng"

    def __str__(self) -> str:
        return str(self.id)  # the id: the admin history log stores it; admin shows names


class Account(Entry):
    """A social-media account. Công khai / Cá nhân is its sensitivity (PUBLIC by default;
    Cá nhân through an override or NSFW), not a field of its own."""

    platform = models.ForeignKey(
        Platform, on_delete=models.PROTECT, related_name="+", verbose_name="nền tảng"
    )
    handle = models.CharField(
        verbose_name="handle",
        help_text="Ví dụ: @tenkenh.",
        max_length=HANDLE_MAX_LENGTH,
        blank=True,
        default="",
    )
    # Null when unknown, so the one-account-per-(platform, id) rule ignores it.
    external_id = models.CharField(  # noqa: DJ001 - null keeps unknown ids out of the unique rule
        verbose_name="ID",
        help_text="Mã số của tài khoản trên nền tảng, nếu biết.",
        max_length=EXTERNAL_ID_MAX_LENGTH,
        null=True,
        blank=True,
    )
    url = models.CharField(
        verbose_name="link",
        help_text="Ví dụ: https://www.tiktok.com/@tenkenh.",
        max_length=URL_MAX_LENGTH,
        blank=True,
        default="",
    )
    # Chủ tài khoản: a link to another entry, shown only when the person is visible too.
    # Not `person`: Entry already has that name (the reverse of Person's parent link).
    holder = models.ForeignKey(
        Person,
        on_delete=models.SET_NULL,
        null=True,
        blank=True,
        related_name="+",
        verbose_name="người sở hữu",
    )
    note = models.TextField(
        verbose_name="ghi chú", help_text="Ví dụ: Kênh đăng video về phim.", blank=True, default=""
    )

    class Meta:
        verbose_name = "tài khoản"
        verbose_name_plural = "tài khoản"
        constraints = [
            models.CheckConstraint(
                condition=models.Q(handle__gt="")
                | models.Q(external_id__gt="")
                | models.Q(url__gt=""),
                name="people_account_has_identity",
                violation_error_message=ACCOUNT_IDENTITY_MESSAGE,
            ),
            models.UniqueConstraint(
                "platform",
                Lower("external_id"),
                condition=models.Q(external_id__isnull=False),
                name="people_account_unique_external_id",
                violation_error_message=ACCOUNT_EXISTS_MESSAGE,
            ),
        ]


FOLLOW_TEXT_MAX_LENGTH = 500


# Newest first: the history's order and the rule for the current decision (one place).
NEWEST_FIRST = ("-decided_on", "-id")


class FollowStatus(models.TextChoices):
    FOLLOWED = "followed", "Đã follow"
    NOT_FOLLOWING = "not_following", "Không follow"
    CONSIDERING = "considering", "Đang cân nhắc"
    UNFOLLOWED = "unfollowed", "Đã unfollow"


class FollowDecision(models.Model):
    """One decision about following an account: a child record that follows the account's
    sensitivity. The newest one (date, then id, which grows with time) is the current."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    account = models.ForeignKey(
        Account, on_delete=models.CASCADE, related_name="decisions", verbose_name="tài khoản"
    )
    status = models.CharField(
        verbose_name="quyết định", max_length=20, choices=FollowStatus.choices
    )
    decided_on = models.DateField(verbose_name="ngày", help_text="Không sau hôm nay.")
    reason = models.CharField(
        verbose_name="lý do",
        help_text="Ví dụ: Nội dung về phim hợp sở thích.",
        max_length=FOLLOW_TEXT_MAX_LENGTH,
        blank=True,
        default="",
    )
    seen_at = models.CharField(
        verbose_name="nơi thấy",
        help_text="Ví dụ: video gợi ý trên TikTok.",
        max_length=FOLLOW_TEXT_MAX_LENGTH,
        blank=True,
        default="",
    )  # Nơi thấy

    class Meta:
        ordering = list(NEWEST_FIRST)
        verbose_name = "quyết định follow"
        verbose_name_plural = "quyết định follow"

    def __str__(self) -> str:
        return str(self.id)  # the id only: reasons of a Cá nhân account must not reach logs


CHARACTER_MAX_LENGTH = 100


class CreditRole(models.TextChoices):
    # In display order: a work's credits are sorted by role, then by position.
    AUTHOR = "author", "Tác giả"
    ARTIST = "artist", "Họa sĩ"
    DIRECTOR = "director", "Đạo diễn"
    SCREENWRITER = "screenwriter", "Biên kịch"
    ACTOR = "actor", "Diễn viên"
    OTHER = "other", "Khác"


# The entry kinds a credit may point to, and the roles each takes. Kinds are strings
# (`app_label.model`), so `people` never imports the work apps; a new work app adds a line.
CREDIT_ROLES: dict[str, tuple[CreditRole, ...]] = {
    "fiction.fiction": (CreditRole.AUTHOR, CreditRole.ARTIST, CreditRole.OTHER),
    "film.film": (CreditRole.DIRECTOR, CreditRole.SCREENWRITER, CreditRole.ACTOR, CreditRole.OTHER),
}

WORK_KIND_LABELS = {"fiction.fiction": "Truyện", "film.film": "Phim"}


class Credit(models.Model):
    """A person's part in a work (a story's author, a film's actor): a link between two
    entries, shown only when both are visible (`vault.selectors.visible_links`)."""

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    work = models.ForeignKey(
        Entry, on_delete=models.CASCADE, related_name="+", verbose_name="tác phẩm"
    )
    person = models.ForeignKey(
        Person, on_delete=models.CASCADE, related_name="+", verbose_name="người"
    )
    role = models.CharField(verbose_name="vai trò", max_length=20, choices=CreditRole.choices)
    character = models.CharField(
        verbose_name="nhân vật",
        help_text="Ví dụ: Nhân vật chính.",
        max_length=CHARACTER_MAX_LENGTH,
        blank=True,
        default="",
    )
    position = models.PositiveSmallIntegerField(
        verbose_name="thứ tự", help_text="Số nhỏ đứng trước, ví dụ: 1.", default=0
    )  # the owner's order in the work
    # Sync revision: a new UUIDv7 on every write; SEED_REV for a seeded row (docs/modules/sync.md).
    rev = models.UUIDField(default=new_id, editable=False)

    class Meta:
        verbose_name = "người tham gia"
        verbose_name_plural = "người tham gia"
        constraints = [
            models.UniqueConstraint(
                fields=["work", "person", "role"],
                name="people_credit_unique",
                violation_error_message=DUPLICATE_CREDIT_MESSAGE,
            ),
            models.CheckConstraint(
                condition=models.Q(character="") | models.Q(role="actor"),
                name="people_credit_character_only_for_actors",
                violation_error_message="Chỉ diễn viên mới có nhân vật.",
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)  # the id only: names and characters must not reach logs
