"""A person's relationships with the owner (docs/modules/people.md → Slice 1)."""

from __future__ import annotations

import unicodedata
from datetime import timedelta
from uuid import UUID

import pytest
from django.db import IntegrityError, connection, transaction
from django.test import Client
from django.test.utils import CaptureQueriesContext

from apps.fiction.tests.factories import make_fiction
from apps.people import imports as people_imports
from apps.people import selectors, services
from apps.people.exports import COLUMNS, people_rows
from apps.people.models import (
    CreditRole,
    Person,
    PersonRelationship,
    PersonRole,
    RelationshipKind,
)
from apps.people.services import InvalidPersonValue, MeHasNoRelationship, PersonDetails
from apps.people.tests.factories import PRIVATE, T0, make_person
from apps.portability.importers import ImportContext
from apps.vault import services as vault
from apps.vault.models import NameLanguage, SyncChange
from shared.privacy import PrivacyMode
from shared.text import normalize_name
from tests.helpers import make_owner_client

PUBLIC = PrivacyMode.PUBLIC

EXPECTED_ME_MESSAGE = (
    "“Chính tôi” không có quan hệ với chính mình: bỏ chọn các quan hệ, xóa mô tả và bỏ "
    "tick “Không còn liên lạc”."
)
EXPECTED_INVALID_MESSAGE = (
    "Người cần có tên và loại người; năm sinh từ 1000 đến 2100, chiều cao từ 50 đến 250 cm, "
    "cân nặng từ 20 đến 300 kg; sinh nhật cần ngày và tháng có thật; quan hệ phải có trong "
    "danh sách và mô tả quan hệ tối đa 200 ký tự."
)


@pytest.mark.django_db
def test_none_stranger_and_empty_store_no_row_and_read_as_stranger() -> None:
    default = make_person("Mặc định")
    stranger = make_person(
        "Người lạ rõ", details=PersonDetails(relationships=[RelationshipKind.STRANGER])
    )
    empty = make_person("Rỗng", details=PersonDetails(relationships=[]))
    assert not PersonRelationship.objects.exists()
    for person in (default, stranger, empty):
        loaded = selectors.get_person(person.pk, mode=PRIVATE)
        assert selectors.relationship_kinds(loaded) == [RelationshipKind.STRANGER]
        assert selectors.relationship_text(loaded) == "Người lạ"


@pytest.mark.django_db
def test_relationship_kinds_refuses_an_unprefetched_person() -> None:
    person = make_person("Chưa tải quan hệ")
    raw = Person.objects.get(pk=person.pk)
    with pytest.raises(AttributeError):
        selectors.relationship_kinds(raw)


@pytest.mark.django_db
def test_several_kinds_stranger_and_doubles_normalise_and_keep_enum_order() -> None:
    both = make_person(
        "Bạn và đồng nghiệp",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["colleague", "friend"]),
    )
    with_stranger = make_person(
        "Lạ với bạn",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["stranger", "friend"]),
    )
    doubles = make_person(
        "Trùng",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["friend", "friend", "family", "friend"]),
    )
    assert selectors.relationship_kinds(both) == [
        RelationshipKind.FRIEND,
        RelationshipKind.COLLEAGUE,
    ]
    assert selectors.relationship_text(both) == "Bạn bè, Đồng nghiệp"
    assert selectors.relationship_kinds(with_stranger) == [RelationshipKind.FRIEND]
    assert list(
        PersonRelationship.objects.filter(person=with_stranger).values_list("kind", flat=True)
    ) == [RelationshipKind.FRIEND]
    assert selectors.relationship_kinds(doubles) == [
        RelationshipKind.FAMILY,
        RelationshipKind.FRIEND,
    ]
    assert PersonRelationship.objects.filter(person=doubles).count() == 2


@pytest.mark.django_db
def test_replacing_relationships_keeps_the_row_of_a_kind_that_stays() -> None:
    person = make_person(
        "Trần Thị B",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["friend", "colleague"]),
    )
    friend_row = PersonRelationship.objects.get(person=person, kind=RelationshipKind.FRIEND)
    updated = services.update_person(
        person.pk,
        mode=PRIVATE,
        now=T0 + timedelta(minutes=1),
        changes={"relationships": ["friend", "family"]},
    )
    assert selectors.relationship_kinds(updated) == [
        RelationshipKind.FAMILY,
        RelationshipKind.FRIEND,
    ]
    kept = PersonRelationship.objects.get(person=person, kind=RelationshipKind.FRIEND)
    assert kept.pk == friend_row.pk
    assert not PersonRelationship.objects.filter(
        person=person, kind=RelationshipKind.COLLEAGUE
    ).exists()


@pytest.mark.django_db
def test_people_created_without_relationships_key_by_credit_or_import_are_strangers() -> None:
    plain = services.create_person(
        mode=PRIVATE,
        now=T0,
        names=[vault.NewName("Tác giả", NameLanguage.VI)],
        role=PersonRole.CREATOR,
    )
    story = make_fiction("Truyện thử")
    credit = services.credit_new_person(
        story.pk, mode=PRIVATE, now=T0, name="Họa sĩ mới", role=CreditRole.ARTIST
    )
    key = normalize_name("Tác giả nhập")
    context = ImportContext(people={key: None})
    people_imports.write_credits(
        story.pk,
        [people_imports.CreditValue("Tác giả nhập", CreditRole.AUTHOR, "")],
        mode=PRIVATE,
        now=T0,
        context=context,
    )
    imported_id = context.people[key]
    assert imported_id is not None
    assert not PersonRelationship.objects.exists()
    for pk in (plain.pk, credit.person_id, imported_id):
        loaded = selectors.get_person(pk, mode=PRIVATE)
        assert selectors.relationship_kinds(loaded) == [RelationshipKind.STRANGER]


@pytest.mark.parametrize(
    "changes",
    [
        {"relationships": ["enemy"]},
        {"relationships": "friend"},
        {"relationships": None},
        {"relationship_note": "x" * 201},
        {"relationship_note": None},
        {"lost_contact": None},
        {"lost_contact": 1},
        {"lost_contact": "true"},
    ],
)
@pytest.mark.django_db
def test_invalid_relationship_values_are_refused_by_the_service(
    changes: dict[str, object],
) -> None:
    assert InvalidPersonValue.public_message == EXPECTED_INVALID_MESSAGE
    with pytest.raises(InvalidPersonValue):
        make_person(
            details=PersonDetails(**changes)  # type: ignore[arg-type]  # testing runtime refusal
        )
    person = make_person("Hợp lệ")
    with pytest.raises(InvalidPersonValue):
        services.update_person(person.pk, mode=PRIVATE, now=T0, changes=changes)


@pytest.mark.django_db
def test_relationship_note_is_nfc_and_trimmed() -> None:
    raw = unicodedata.normalize("NFD", "  anh họ đại học  ")
    person = make_person(
        "Nguyễn Văn A",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["family"], relationship_note=raw),
    )
    expected = unicodedata.normalize("NFC", "anh họ đại học")
    assert person.relationship_note == expected
    updated = services.update_person(
        person.pk,
        mode=PRIVATE,
        now=T0,
        changes={"relationship_note": unicodedata.normalize("NFD", "  bạn cũ  ")},
    )
    assert updated.relationship_note == unicodedata.normalize("NFC", "bạn cũ")


@pytest.mark.django_db
def test_one_stamp_per_change_and_none_for_same_choice_in_another_order() -> None:
    person = make_person(
        "Trần Thị B",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["friend", "colleague"]),
    )
    rev = person.rev
    before_count = SyncChange.objects.filter(entity_id=person.pk).count()
    same = services.update_person(
        person.pk,
        mode=PRIVATE,
        now=T0 + timedelta(minutes=1),
        changes={"relationships": ["colleague", "friend", "stranger", "friend"]},
    )
    assert same.rev == rev
    assert SyncChange.objects.filter(entity_id=person.pk).count() == before_count

    changed = services.update_person(
        person.pk,
        mode=PRIVATE,
        now=T0 + timedelta(minutes=2),
        changes={
            "relationships": ["family", "friend"],
            "relationship_note": "anh họ",
            "lost_contact": True,
        },
    )
    assert changed.rev != rev
    assert SyncChange.objects.filter(entity_id=person.pk).count() == before_count + 1

    stranger = make_person("Người lạ")
    s_rev = stranger.rev
    s_count = SyncChange.objects.filter(entity_id=stranger.pk).count()
    for same_choice in ([], ["stranger"]):
        again = services.update_person(
            stranger.pk,
            mode=PRIVATE,
            now=T0 + timedelta(minutes=3),
            changes={"relationships": same_choice},
        )
        assert again.rev == s_rev
        assert SyncChange.objects.filter(entity_id=stranger.pk).count() == s_count


@pytest.mark.parametrize(
    ("bad_details", "bad_changes"),
    [
        (PersonDetails(relationships=["friend"]), {"relationships": ["friend"]}),
        (PersonDetails(relationship_note="tự ghi"), {"relationship_note": "tự ghi"}),
        (PersonDetails(lost_contact=True), {"lost_contact": True}),
    ],
)
@pytest.mark.django_db
def test_me_refuses_any_of_the_three_on_create_update_and_role_change_alone(
    bad_details: PersonDetails, bad_changes: dict[str, object]
) -> None:
    assert MeHasNoRelationship.public_message == EXPECTED_ME_MESSAGE
    with pytest.raises(MeHasNoRelationship) as created:
        make_person("Tôi", role=PersonRole.ME, details=bad_details)
    assert created.value.public_message == EXPECTED_ME_MESSAGE
    assert not Person.objects.exists()

    other = make_person("Bạn", role=PersonRole.ACQUAINTANCE, details=bad_details)
    with pytest.raises(MeHasNoRelationship):
        services.update_person(other.pk, mode=PRIVATE, now=T0, changes={"role": PersonRole.ME})
    other.refresh_from_db()
    assert other.role == PersonRole.ACQUAINTANCE

    me = make_person("Tôi", role=PersonRole.ME)
    with pytest.raises(MeHasNoRelationship):
        services.update_person(me.pk, mode=PRIVATE, now=T0, changes=bad_changes)
    assert selectors.relationship_kinds(selectors.get_person(me.pk, mode=PRIVATE)) == []


@pytest.mark.django_db
def test_me_accepts_stranger_and_shows_nothing() -> None:
    me = make_person(
        "Tôi",
        role=PersonRole.ME,
        details=PersonDetails(relationships=[RelationshipKind.STRANGER]),
    )
    assert selectors.relationship_kinds(me) == []
    assert selectors.relationship_text(me) == ""
    rev = me.rev
    again = services.update_person(
        me.pk, mode=PRIVATE, now=T0, changes={"relationships": ["stranger"]}
    )
    assert again.rev == rev
    assert selectors.relationship_kinds(again) == []


@pytest.mark.django_db
def test_database_refuses_stranger_and_duplicate_kind() -> None:
    person = make_person("Người thử")
    with pytest.raises(IntegrityError), transaction.atomic():
        PersonRelationship.objects.create(person=person, kind=RelationshipKind.STRANGER)
    PersonRelationship.objects.create(person=person, kind=RelationshipKind.FRIEND)
    with pytest.raises(IntegrityError), transaction.atomic():
        PersonRelationship.objects.create(person=person, kind=RelationshipKind.FRIEND)


@pytest.mark.django_db
def test_filters_by_kind_stranger_lost_contact_and_visibility() -> None:
    me = make_person("Tôi", role=PersonRole.ME)
    stranger = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    family = make_person(
        "Cousin", role=PersonRole.ACQUAINTANCE, details=PersonDetails(relationships=["family"])
    )
    partner = make_person(
        "Partner", role=PersonRole.ACQUAINTANCE, details=PersonDetails(relationships=["partner"])
    )
    friend_colleague = make_person(
        "B",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["friend", "colleague"], lost_contact=True),
    )
    other = make_person(
        "Khác", role=PersonRole.ACQUAINTANCE, details=PersonDetails(relationships=["other"])
    )
    hidden = make_person(
        "Bạn CANARY-PRIVATE",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["friend"], lost_contact=True),
        nsfw=True,
    )
    trashed = make_person(
        "Đã xóa",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationships=["friend"], lost_contact=True),
    )
    vault.trash_entry(trashed.pk, mode=PRIVATE, now=T0)

    def ids(
        mode: PrivacyMode = PUBLIC,
        *,
        relationship: str | None = None,
        lost_contact: bool | None = None,
    ) -> set[UUID]:
        return {
            p.pk
            for p in selectors.list_people(
                mode=mode, relationship=relationship, lost_contact=lost_contact
            )
        }

    assert ids(relationship=RelationshipKind.FAMILY) == {family.pk}
    assert ids(relationship=RelationshipKind.PARTNER) == {partner.pk}
    assert ids(relationship=RelationshipKind.FRIEND) == {friend_colleague.pk}
    assert ids(relationship=RelationshipKind.COLLEAGUE) == {friend_colleague.pk}
    assert ids(relationship=RelationshipKind.OTHER) == {other.pk}
    assert ids(relationship=RelationshipKind.STRANGER) == {stranger.pk}
    assert me.pk not in ids(PRIVATE, relationship=RelationshipKind.STRANGER)
    assert ids(lost_contact=True) == {friend_colleague.pk}
    assert ids(lost_contact=False) == {me.pk, stranger.pk, family.pk, partner.pk, other.pk}
    assert ids(relationship=RelationshipKind.FRIEND, lost_contact=True) == {friend_colleague.pk}
    assert ids(PRIVATE, relationship=RelationshipKind.FRIEND, lost_contact=True) == {
        friend_colleague.pk,
        hidden.pk,
    }
    assert trashed.pk not in ids(PRIVATE, relationship=RelationshipKind.FRIEND)


@pytest.mark.django_db
def test_stranger_with_note_or_lost_contact_can_be_saved_filtered_exported_and_made_me() -> None:
    noted = make_person(
        "Hàng xóm",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationship_note="nhà kế bên"),
    )
    ticked = make_person(
        "Người cũ",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(lost_contact=True),
    )
    both = make_person(
        "Chuyển thành tôi",
        role=PersonRole.ACQUAINTANCE,
        details=PersonDetails(relationship_note="tạm", lost_contact=True),
    )
    strangers = {
        p.pk for p in selectors.list_people(mode=PUBLIC, relationship=RelationshipKind.STRANGER)
    }
    assert strangers == {noted.pk, ticked.pk, both.pk}
    lost_strangers = {
        p.pk
        for p in selectors.list_people(
            mode=PUBLIC, relationship=RelationshipKind.STRANGER, lost_contact=True
        )
    }
    assert lost_strangers == {ticked.pk, both.pk}

    exported = {
        r.cells[0]: dict(zip(COLUMNS, r.cells, strict=True))["Quan hệ với tôi"]
        for r in people_rows(mode=PUBLIC)
    }
    assert exported["Hàng xóm"] == "Người lạ · nhà kế bên"
    assert exported["Người cũ"] == "Người lạ · không còn liên lạc"
    assert exported["Chuyển thành tôi"] == "Người lạ · tạm · không còn liên lạc"

    me = services.update_person(
        both.pk,
        mode=PUBLIC,
        now=T0,
        changes={"role": PersonRole.ME, "relationship_note": "", "lost_contact": False},
    )
    assert (me.role, me.relationship_note, me.lost_contact) == (PersonRole.ME, "", False)
    assert selectors.relationship_kinds(me) == []


@pytest.mark.django_db
def test_query_count_is_constant_for_two_and_twenty_people() -> None:
    client: Client = make_owner_client()

    def measure() -> tuple[int, int, int]:
        with CaptureQueriesContext(connection) as list_q:
            for person in selectors.list_people(mode=PUBLIC):
                selectors.relationship_text(person)
        with CaptureQueriesContext(connection) as api_q:
            response = client.get("/api/people?limit=50")
            assert response.status_code == 200
        with CaptureQueriesContext(connection) as export_q:
            list(people_rows(mode=PUBLIC))
        return len(list_q), len(api_q), len(export_q)

    for index in range(2):
        make_person(
            f"Người {index}",
            role=PersonRole.ACQUAINTANCE,
            details=PersonDetails(relationships=["friend", "colleague"]),
        )
    two = measure()
    for index in range(2, 20):
        make_person(
            f"Người {index}",
            role=PersonRole.ACQUAINTANCE,
            details=PersonDetails(relationships=["family", "friend"]),
        )
    twenty = measure()
    assert two == twenty
