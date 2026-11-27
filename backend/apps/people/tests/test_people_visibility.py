"""What PUBLIC mode may see of people and their links (docs/modules/people.md → Privacy)."""

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.people import selectors, services
from apps.people.models import Person, PersonRole
from apps.people.services import PersonDetails
from apps.people.tests.factories import PRIVATE, T0, link, make_person
from apps.vault.models import Entry, NameLanguage
from apps.vault.selectors import EntryNotFound, NotFoundError, visible
from apps.vault.services import NewName, PrivateRecordNeedsPrivateMode, PublicModeCanOnlyHide
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PUBLIC = PrivacyMode.PUBLIC
PUBLIC_ROLES = {PersonRole.CREATOR, PersonRole.PUBLIC_FIGURE}


def shown(person: Person) -> bool:
    return visible(Entry.objects.filter(pk=person.pk), mode=PUBLIC).exists()


@pytest.mark.django_db
def test_the_role_decides_the_default() -> None:
    for role in PersonRole:
        assert shown(make_person(f"Người {role}", role=role)) is (role in PUBLIC_ROLES)


@pytest.mark.django_db
def test_me_can_never_be_pinned_public() -> None:
    me = make_person("Tôi CANARY-PRIVATE", role=PersonRole.ME, override=Sensitivity.PUBLIC)
    friend = make_person("Bạn", role=PersonRole.ACQUAINTANCE, override=Sensitivity.PUBLIC)
    assert shown(me) is False
    assert shown(friend) is True  # the owner may show an acquaintance on purpose


@pytest.mark.django_db
def test_public_mode_never_creates_or_makes_a_private_person() -> None:
    for role in (PersonRole.ACQUAINTANCE, PersonRole.ME):
        with pytest.raises(PrivateRecordNeedsPrivateMode):
            services.create_person(
                mode=PUBLIC, now=T0, names=[NewName("Riêng", NameLanguage.VI)], role=role,
                details=PersonDetails(),
            )  # fmt: skip
    with pytest.raises(PublicModeCanOnlyHide):
        services.create_person(
            mode=PUBLIC, now=T0, names=[NewName("Ghim", NameLanguage.VI)], role=PersonRole.CREATOR,
            details=PersonDetails(), sensitivity_override=Sensitivity.PUBLIC,
        )  # fmt: skip
    assert not Person.objects.exists()
    writer = make_person("Nhà văn")
    for role in (PersonRole.ACQUAINTANCE, PersonRole.ME):
        with pytest.raises(PrivateRecordNeedsPrivateMode):
            services.update_person(writer.pk, mode=PUBLIC, now=T0, changes={"role": role})
    writer.refresh_from_db()
    assert writer.role == PersonRole.CREATOR


@pytest.mark.django_db
def test_a_hidden_person_looks_missing_everywhere() -> None:
    hidden = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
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
                writer.pk, mode=PUBLIC, now=T0, other_id=person_id, kind="friend",
                in_contact=True, description="",
            )  # fmt: skip


@pytest.mark.django_db
def test_a_link_to_a_hidden_person_vanishes() -> None:
    writer = make_person("Nhà văn")
    idol = make_person("Idol", role=PersonRole.PUBLIC_FIGURE)
    friend = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    shown_link = link(writer, idol)
    hidden_link = link(writer, friend, description="Bí mật CANARY-PRIVATE")
    assert [v.id for v in selectors.list_relationships(writer.pk, mode=PUBLIC)] == [shown_link.pk]
    for relationship_id in (hidden_link.pk, new_id()):
        with pytest.raises(NotFoundError):
            selectors.get_relationship(relationship_id, mode=PUBLIC)
        with pytest.raises(NotFoundError):
            services.update_relationship(
                relationship_id, mode=PUBLIC, now=T0, changes={"description": "x"}
            )
        with pytest.raises(NotFoundError):
            services.remove_relationship(relationship_id, mode=PUBLIC, now=T0)
    assert len(selectors.list_relationships(writer.pk, mode=PRIVATE)) == 2


# --- property: role, NSFW and override decide PUBLIC, and "Chính tôi" never ----------

specs = st.lists(
    st.tuples(
        st.sampled_from(list(PersonRole)),
        st.booleans(),
        st.sampled_from([None, Sensitivity.PUBLIC, Sensitivity.PRIVATE]),
    ),
    max_size=6,
)


@pytest.mark.django_db
@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=specs)
def test_public_people_are_exactly_the_expected_ones(
    specs: list[tuple[PersonRole, bool, Sensitivity | None]],
) -> None:
    Entry.objects.all().delete()
    expected = set()
    me_made = False
    for number, (role, nsfw, override) in enumerate(specs):
        if role is PersonRole.ME:
            if me_made:
                continue
            me_made = True
        person = make_person(f"Người {number}", role=role, nsfw=nsfw, override=override)
        by_pin = override is Sensitivity.PUBLIC and role is not PersonRole.ME
        by_default = override is None and role in PUBLIC_ROLES
        if not nsfw and (by_pin or by_default):
            expected.add(person.pk)
    assert {p.pk for p in selectors.list_people(mode=PUBLIC)} == expected
