"""People: fields, ranges, birthdays, one "Chính tôi" (docs/modules/people.md → Slice 1)."""

import unicodedata
from datetime import timedelta
from uuid import UUID

import pytest

from apps.people import selectors, services
from apps.people.models import Gender, Person, PersonRole
from apps.people.services import InvalidPersonValue, OnlyOneMe, PersonDetails
from apps.people.tests.factories import PRIVATE, T0, make_person
from apps.vault import services as vault
from apps.vault.models import Country, Tag
from apps.vault.selectors import EntryNotFound, search_module
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.django_db
def test_create_keeps_every_field() -> None:
    korea = Country.objects.get(code="KR")
    details = PersonDetails(
        country_id=korea.pk, gender=Gender.FEMALE, birth_year=1995, birth_month=2,
        birth_day=14, note=unicodedata.normalize("NFD", "  Ca sĩ  "),
    )  # fmt: skip
    person = make_person("Idol thử", role=PersonRole.PUBLIC_FIGURE, details=details)
    person.refresh_from_db()
    assert person.kind == Person.entry_kind()
    assert (person.role, person.country_id, person.gender) == (
        PersonRole.PUBLIC_FIGURE, korea.pk, Gender.FEMALE,
    )  # fmt: skip
    assert (person.birth_year, person.birth_month, person.birth_day) == (1995, 2, 14)
    assert person.note == unicodedata.normalize("NFC", "Ca sĩ")


@pytest.mark.parametrize(
    "details",
    [
        PersonDetails(birth_year=999),
        PersonDetails(birth_year=3000),
        PersonDetails(gender="robot"),
        PersonDetails(birth_month=2),  # a birthday needs both month and day
        PersonDetails(birth_month=4, birth_day=31),
        PersonDetails(birth_year=1995, birth_month=2, birth_day=29),
        PersonDetails(birth_month=13, birth_day=1),
    ],
)
@pytest.mark.django_db
def test_bad_values_are_refused(details: PersonDetails) -> None:
    with pytest.raises(InvalidPersonValue):
        make_person(details=details)
    assert not Person.objects.exists()


@pytest.mark.django_db
def test_a_birthday_may_be_known_without_the_year() -> None:
    person = make_person(details=PersonDetails(birth_month=2, birth_day=29))
    assert (person.birth_year, person.birth_month, person.birth_day) == (None, 2, 29)
    with pytest.raises(InvalidPersonValue):  # 29/2 does not exist in 1995
        services.update_person(person.pk, mode=PRIVATE, now=T0, changes={"birth_year": 1995})
    leap = services.update_person(person.pk, mode=PRIVATE, now=T0, changes={"birth_year": 1996})
    assert leap.birth_year == 1996


@pytest.mark.django_db
def test_an_unknown_role_is_refused() -> None:
    with pytest.raises(InvalidPersonValue):
        make_person(role="robot")  # type: ignore[arg-type]


@pytest.mark.django_db
def test_there_is_only_one_me() -> None:
    make_person("Tôi", role=PersonRole.ME)
    with pytest.raises(OnlyOneMe):
        make_person("Tôi nữa", role=PersonRole.ME)
    other = make_person("Bạn", role=PersonRole.ACQUAINTANCE)
    with pytest.raises(OnlyOneMe):
        services.update_person(other.pk, mode=PRIVATE, now=T0, changes={"role": PersonRole.ME})
    assert Person.objects.filter(role=PersonRole.ME).count() == 1


@pytest.mark.django_db
def test_update_changes_only_the_keys_given() -> None:
    person = make_person(details=PersonDetails(birth_year=1995))
    changed = services.update_person(
        person.pk, mode=PRIVATE, now=T0, changes={"gender": Gender.FEMALE, "note": "Mới"}
    )
    assert (changed.birth_year, changed.gender, changed.note) == (1995, Gender.FEMALE, "Mới")
    rev = changed.rev
    same = services.update_person(person.pk, mode=PRIVATE, now=T0, changes={})
    assert Person.objects.get(pk=person.pk).rev == rev == same.rev  # no change, no write
    for unknown in ({"nsfw": True}, {"height_cm": 170}, {"weight_kg": 60}):
        with pytest.raises(InvalidPersonValue) as exc_info:
            services.update_person(person.pk, mode=PRIVATE, now=T0, changes=unknown)
        assert exc_info.value.public_message == (
            "Người cần có tên và loại người; năm sinh từ 1000 đến 2100; sinh nhật cần ngày và "
            "tháng có thật; quan hệ phải có trong danh sách và mô tả quan hệ tối đa 200 ký tự."
        )


@pytest.mark.django_db
def test_a_trashed_person_cannot_be_read_or_changed() -> None:
    person = make_person()
    vault.trash_entry(person.pk, mode=PRIVATE, now=T0)
    with pytest.raises(EntryNotFound):
        selectors.get_person(person.pk, mode=PRIVATE)
    with pytest.raises(EntryNotFound):
        services.update_person(person.pk, mode=PRIVATE, now=T0, changes={"note": "x"})


@pytest.mark.django_db
def test_list_filters_and_order() -> None:
    korea = Country.objects.get(code="KR")
    writer = make_person("Nhà văn", at=T0)
    idol = make_person(
        "Idol", role=PersonRole.PUBLIC_FIGURE, details=PersonDetails(country_id=korea.pk),
        at=T0 + timedelta(days=1),
    )  # fmt: skip
    he = Tag.objects.get(name="HE")
    vault.tag_entry(writer.pk, he.pk, mode=PRIVATE, now=T0)

    def ids(**filters: object) -> list[UUID]:
        return [p.pk for p in selectors.list_people(mode=PRIVATE, **filters)]  # type: ignore[arg-type]

    assert ids() == [idol.pk, writer.pk]
    assert ids(role=PersonRole.PUBLIC_FIGURE) == [idol.pk]
    assert ids(country_id=korea.pk) == [idol.pk]
    assert ids(tag_ids=[he.pk]) == [writer.pk]


@pytest.mark.django_db
def test_search_finds_a_person_by_note_and_relationship_note() -> None:
    person = make_person(
        "Người thử",
        details=PersonDetails(note="Viết truyện kiếm hiệp", relationship_note="anh họ ngoại"),
    )
    for term in ("kiếm hiệp", "anh họ ngoại"):
        page = search_module(term, mode=PUBLIC, module="people", tag_ids=[], limit=10)
        assert [e.pk for e in page.items] == [person.pk]
