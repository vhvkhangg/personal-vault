"""What PUBLIC mode may see of people and their links: only NSFW hides (docs/privacy.md)."""

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.people import selectors, services
from apps.people.models import Person, PersonRole, Relationship
from apps.people.selectors import ENDS
from apps.people.services import HiddenMeExists, OnlyOneMe, PersonDetails
from apps.people.tests.factories import PRIVATE, T0, link, make_person
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import (
    NSFW_EXACT_MESSAGE,
    EntryNotFound,
    NotFoundError,
    search_module,
    visible,
    visible_links,
)
from apps.vault.services import NewName, NsfwNeedsPin, trash_entry
from shared.ids import new_id
from shared.privacy import PrivacyMode

PUBLIC = PrivacyMode.PUBLIC


@pytest.mark.parametrize("role", list(PersonRole))
@pytest.mark.django_db
def test_a_person_of_any_role_is_created_read_and_changed_without_the_pin(
    role: PersonRole,
) -> None:
    person = services.create_person(
        mode=PUBLIC, now=T0, names=[NewName("Người mẫu", NameLanguage.VI)], role=role,
        details=PersonDetails(birth_year=1995, note="Ghi chú đầy đủ"),
    )  # fmt: skip
    shown = selectors.get_person(person.pk, mode=PUBLIC)
    assert (shown.role, shown.birth_year, shown.note) == (role, 1995, "Ghi chú đầy đủ")
    assert [p.pk for p in selectors.list_people(mode=PUBLIC, role=role)] == [person.pk]
    found = search_module("người mẫu", mode=PUBLIC, module="people", tag_ids=[], limit=10)
    assert [e.pk for e in found.items] == [person.pk]
    changed = services.update_person(person.pk, mode=PUBLIC, now=T0, changes={"note": "Mới"})
    assert changed.note == "Mới"


@pytest.mark.parametrize("role", [PersonRole.ACQUAINTANCE, PersonRole.ME])
@pytest.mark.django_db
def test_a_role_changes_to_any_other_without_the_pin(role: PersonRole) -> None:
    writer = make_person("Nhà văn")
    changed = services.update_person(writer.pk, mode=PUBLIC, now=T0, changes={"role": role})
    assert changed.role == role


@pytest.mark.django_db
def test_an_nsfw_person_needs_the_pin() -> None:
    names = [NewName("Người CANARY-PRIVATE", NameLanguage.VI)]
    with pytest.raises(NsfwNeedsPin):
        services.create_person(
            mode=PUBLIC, now=T0, names=names, role=PersonRole.CREATOR, details=PersonDetails(),
            nsfw=True,
        )  # fmt: skip
    assert not Person.objects.exists()
    made = services.create_person(
        mode=PRIVATE, now=T0, names=names, role=PersonRole.CREATOR, details=PersonDetails(),
        nsfw=True,
    )  # fmt: skip
    assert made.nsfw
    with pytest.raises(EntryNotFound):
        selectors.get_person(made.pk, mode=PUBLIC)


@pytest.mark.parametrize("trashed", [False, True])
@pytest.mark.django_db
def test_a_second_me_is_refused_and_a_hidden_first_one_gets_only_the_fixed_text(
    trashed: bool,
) -> None:
    me = make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME, nsfw=True)
    writer = make_person("Nhà văn")
    if trashed:
        trash_entry(me.pk, mode=PRIVATE, now=T0)

    def second(mode: PrivacyMode) -> None:
        services.create_person(
            mode=mode, now=T0, names=[NewName("Tôi", NameLanguage.VI)], role=PersonRole.ME,
            details=PersonDetails(),
        )  # fmt: skip

    with pytest.raises(HiddenMeExists) as created:
        second(PUBLIC)
    with pytest.raises(HiddenMeExists) as changed:
        services.update_person(writer.pk, mode=PUBLIC, now=T0, changes={"role": PersonRole.ME})
    for raised in (created, changed):
        assert raised.value.public_message == NSFW_EXACT_MESSAGE
    with pytest.raises(OnlyOneMe) as seen:  # with the PIN the plain answer
        second(PRIVATE)
    assert seen.value.public_message == OnlyOneMe.public_message
    writer.refresh_from_db()
    assert writer.role == PersonRole.CREATOR


@pytest.mark.django_db
def test_a_second_me_beside_a_shown_one_gets_the_plain_answer() -> None:
    make_person("Tôi", role=PersonRole.ME)
    with pytest.raises(OnlyOneMe) as raised:
        services.create_person(
            mode=PUBLIC, now=T0, names=[NewName("Tôi nữa", NameLanguage.VI)], role=PersonRole.ME,
            details=PersonDetails(),
        )  # fmt: skip
    assert raised.value.public_message == OnlyOneMe.public_message


@pytest.mark.django_db
def test_a_hidden_person_looks_missing_everywhere() -> None:
    hidden = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE, nsfw=True)
    writer = make_person("Nhà văn")
    for person_id in (hidden.pk, new_id()):
        with pytest.raises(EntryNotFound):
            selectors.get_person(person_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.list_relationships(person_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            services.update_person(person_id, mode=PUBLIC, now=T0, changes={"note": "x"})
        with pytest.raises(EntryNotFound):  # as the other end too
            services.add_relationship(
                writer.pk, mode=PUBLIC, other_id=person_id, kind="friend",
                in_contact=True, description="",
            )  # fmt: skip


@pytest.mark.django_db
def test_a_link_to_an_acquaintance_shows_and_one_to_a_hidden_person_vanishes() -> None:
    writer = make_person("Nhà văn")
    friend = make_person("Bạn", role=PersonRole.ACQUAINTANCE)
    hidden = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE, nsfw=True)
    shown_link = link(writer, friend, description="Bạn học")
    hidden_link = link(writer, hidden, description="Bí mật CANARY-PRIVATE")
    [view] = selectors.list_relationships(writer.pk, mode=PUBLIC)
    assert (view.id, view.description) == (shown_link.pk, "Bạn học")
    for relationship_id in (hidden_link.pk, new_id()):
        with pytest.raises(NotFoundError):
            selectors.get_relationship(relationship_id, mode=PUBLIC)
        with pytest.raises(NotFoundError):
            services.update_relationship(relationship_id, mode=PUBLIC, changes={"description": "x"})
        with pytest.raises(NotFoundError):
            services.remove_relationship(relationship_id, mode=PUBLIC)
    assert len(selectors.list_relationships(writer.pk, mode=PRIVATE)) == 2


# --- property: only the NSFW mark decides PUBLIC, never the role ----------------------

specs = st.lists(st.tuples(st.sampled_from(list(PersonRole)), st.booleans()), max_size=6)


@pytest.mark.django_db
@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=specs)
def test_public_people_are_exactly_the_expected_ones(specs: list[tuple[PersonRole, bool]]) -> None:
    Entry.objects.all().delete()
    expected = set()
    me_made = False
    for number, (role, nsfw) in enumerate(specs):
        if role is PersonRole.ME:
            if me_made:
                continue
            me_made = True
        name = f"Người {number} CANARY-PRIVATE" if nsfw else f"Người {number}"
        person = make_person(name, role=role, nsfw=nsfw)
        if not nsfw:
            expected.add(person.pk)
    assert {p.pk for p in selectors.list_people(mode=PUBLIC)} == expected


# --- property: a link shows exactly when both of its people do -----------------------

ends = st.tuples(
    st.sampled_from([PersonRole.CREATOR, PersonRole.ACQUAINTANCE]),
    st.booleans(),  # nsfw
    st.booleans(),  # trashed
)


@pytest.mark.django_db
@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(pairs=st.lists(st.tuples(ends, ends), max_size=4))
def test_a_link_shows_exactly_when_both_people_do(
    pairs: list[tuple[tuple[PersonRole, bool, bool], ...]],
) -> None:
    Entry.objects.all().delete()
    links = []
    for number, pair in enumerate(pairs):
        people = []
        for side, (role, nsfw, _) in enumerate(pair):
            name = f"Người {number}-{side} CANARY-PRIVATE"  # may be hidden: marked either way
            people.append(make_person(name, role=role, nsfw=nsfw))
        links.append((link(people[0], people[1]), people))
        for person, (*_, trashed) in zip(people, pair, strict=True):
            if trashed:
                trash_entry(person.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE):
        live = set(visible(Entry.objects.all(), mode=mode).values_list("pk", flat=True))
        expected = {r.pk for r, people in links if all(p.pk in live for p in people)}
        shown_links = set(
            visible_links(Relationship.objects.all(), mode=mode, ends=ENDS).values_list(
                "pk", flat=True
            )
        )
        assert shown_links == expected
