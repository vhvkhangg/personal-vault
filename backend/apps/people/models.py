"""People and the links between them (docs/modules/people.md → Slice 1)."""

from django.db import models

from apps.vault.models import Entry
from shared.ids import new_id

BIRTH_YEAR_MIN, BIRTH_YEAR_MAX = 1000, 2100
HEIGHT_CM_MIN, HEIGHT_CM_MAX = 50, 250
WEIGHT_KG_MIN, WEIGHT_KG_MAX = 20, 300
RELATIONSHIP_DESCRIPTION_MAX_LENGTH = 200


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
    role = models.CharField(max_length=20, choices=PersonRole.choices)
    country = models.ForeignKey(
        "vault.Country", on_delete=models.PROTECT, null=True, blank=True, related_name="+"
    )
    gender = models.CharField(max_length=10, choices=Gender.choices, blank=True, default="")
    birth_year = models.PositiveSmallIntegerField(null=True, blank=True)
    # A birthday is a month and a day, with or without the year.
    birth_month = models.PositiveSmallIntegerField(null=True, blank=True)
    birth_day = models.PositiveSmallIntegerField(null=True, blank=True)
    height_cm = models.PositiveSmallIntegerField(null=True, blank=True)
    weight_kg = models.PositiveSmallIntegerField(null=True, blank=True)
    note = models.TextField(blank=True, default="")

    class Meta:
        verbose_name = "người"
        verbose_name_plural = "người"
        constraints = [
            # One "Chính tôi"; one in the trash counts until it is purged.
            models.UniqueConstraint(
                fields=["role"], condition=models.Q(role="me"), name="people_person_one_me"
            ),
            models.CheckConstraint(
                condition=_between("birth_year", BIRTH_YEAR_MIN, BIRTH_YEAR_MAX),
                name="people_person_birth_year_range",
            ),
            models.CheckConstraint(
                condition=models.Q(birth_month__isnull=True, birth_day__isnull=True)
                | models.Q(
                    birth_month__gte=1, birth_month__lte=12, birth_day__gte=1, birth_day__lte=31
                ),
                name="people_person_birthday_month_and_day",
            ),
            models.CheckConstraint(
                condition=_between("height_cm", HEIGHT_CM_MIN, HEIGHT_CM_MAX),
                name="people_person_height_range",
            ),
            models.CheckConstraint(
                condition=_between("weight_kg", WEIGHT_KG_MIN, WEIGHT_KG_MAX),
                name="people_person_weight_range",
            ),
        ]


class Relationship(models.Model):
    """A link between two people, with no direction: stored with the smaller id first.

    Not an entry: it has no sensitivity of its own and shows only when both people do
    (`vault.selectors.visible_links`).
    """

    id = models.UUIDField(primary_key=True, default=new_id, editable=False)
    person_a = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    person_b = models.ForeignKey(Person, on_delete=models.CASCADE, related_name="+")
    kind = models.CharField(max_length=20, choices=RelationshipKind.choices)
    in_contact = models.BooleanField(default=True)  # Còn liên lạc
    description = models.CharField(
        max_length=RELATIONSHIP_DESCRIPTION_MAX_LENGTH, blank=True, default=""
    )

    class Meta:
        constraints = [
            models.UniqueConstraint(
                fields=["person_a", "person_b", "kind"], name="people_relationship_unique"
            ),
            models.CheckConstraint(
                condition=models.Q(person_a__lt=models.F("person_b")),
                name="people_relationship_ordered_pair",
            ),
        ]

    def __str__(self) -> str:
        return str(self.id)  # the id only: names of PRIVATE people must not reach logs
