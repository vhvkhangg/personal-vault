"""Credits: a person's part in a story or a film (docs/modules/people.md → Slice 5)."""

from __future__ import annotations

import contextlib

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.fiction import selectors as fiction
from apps.fiction.tests.factories import make_fiction
from apps.film import selectors as film
from apps.film.tests.factories import make_film
from apps.people import selectors, services
from apps.people.models import Credit, CreditRole, Person, PersonRole
from apps.people.services import DuplicateCredit, InvalidCredit
from apps.people.tests.factories import PRIVATE, T0, make_person
from apps.vault import services as vault
from apps.vault.models import Entry
from apps.vault.selectors import EntryNotFound
from shared.privacy import PrivacyMode, Sensitivity

PUBLIC = PrivacyMode.PUBLIC


def credit(work: Entry, person: Person, role: CreditRole | str, character: str = "") -> Credit:
    return services.add_credit(
        work.pk, mode=PRIVATE, person_id=person.pk, role=role, character=character
    )


def shown(work: Entry, *, mode: PrivacyMode) -> list[tuple[str, str, int]]:
    return [(c.person.name, c.role, c.position) for c in selectors.list_credits(work.pk, mode=mode)]


@pytest.mark.django_db
def test_a_story_credits_its_author_and_leaves_both_ends_alone() -> None:
    story = make_fiction("Truyện A")
    writer = make_person("Tác giả A")
    before = {e.pk: (e.rev, e.updated_at) for e in (story, writer)}
    made = credit(story, writer, CreditRole.AUTHOR)
    assert (made.work_id, made.person_id, made.character, made.position) == (
        story.pk, writer.pk, "", 1,
    )  # fmt: skip
    # The credit is its own synced record (docs/modules/sync.md → Slice 1): its ends
    # get no new rev or date, so a change to them is never a false conflict.
    assert {e.pk: (e.rev, e.updated_at) for e in Entry.objects.filter(pk__in=before)} == before
    assert made.rev is not None
    assert shown(story, mode=PUBLIC) == [("Tác giả A", CreditRole.AUTHOR, 1)]


@pytest.mark.django_db
def test_roles_must_fit_the_work() -> None:
    story, movie, actor = make_fiction(), make_film(), make_person("Diễn viên")
    with pytest.raises(InvalidCredit):
        credit(story, actor, CreditRole.DIRECTOR)
    with pytest.raises(InvalidCredit):
        credit(movie, actor, CreditRole.AUTHOR)
    with pytest.raises(InvalidCredit):
        credit(story, actor, "hero")
    with pytest.raises(InvalidCredit):  # a character only for an actor
        credit(movie, actor, CreditRole.DIRECTOR, character="Vai chính")
    with pytest.raises(InvalidCredit):
        credit(movie, actor, CreditRole.ACTOR, character="x" * 101)
    with pytest.raises(EntryNotFound):  # a person is not a work
        credit(make_person("Không phải tác phẩm"), actor, CreditRole.OTHER)
    credit(story, actor, CreditRole.OTHER)
    played = credit(movie, actor, CreditRole.ACTOR, character="  Lý Mạc Sầu ")
    assert played.character == "Lý Mạc Sầu"


@pytest.mark.django_db
def test_one_credit_per_person_and_role() -> None:
    movie, person = make_film(), make_person("Đa năng")
    credit(movie, person, CreditRole.DIRECTOR)
    with pytest.raises(DuplicateCredit):
        credit(movie, person, CreditRole.DIRECTOR)
    credit(movie, person, CreditRole.ACTOR)  # another role is another credit
    assert Credit.objects.count() == 2


@pytest.mark.django_db
def test_credits_keep_the_owners_order() -> None:
    movie = make_film()
    a, b, c = make_person("An"), make_person("Bình"), make_person("Chi")
    for person in (b, a):
        credit(movie, person, CreditRole.ACTOR)
    credit(movie, c, CreditRole.DIRECTOR)
    # By role (Đạo diễn before Diễn viên), then in the order given.
    assert shown(movie, mode=PRIVATE) == [
        ("Chi", CreditRole.DIRECTOR, 3), ("Bình", CreditRole.ACTOR, 1),
        ("An", CreditRole.ACTOR, 2),
    ]  # fmt: skip
    first = Credit.objects.get(person=a)
    services.update_credit(first.pk, mode=PRIVATE, changes={"position": 1})
    assert [name for name, _, _ in shown(movie, mode=PRIVATE)] == ["Chi", "An", "Bình"]
    with pytest.raises(InvalidCredit):
        services.update_credit(first.pk, mode=PRIVATE, changes={"position": 0})


@pytest.mark.django_db
def test_update_and_remove() -> None:
    movie, actor = make_film(), make_person("Diễn viên")
    played = credit(movie, actor, CreditRole.ACTOR, character="Vai A")
    changed = services.update_credit(played.pk, mode=PRIVATE, changes={"character": "Vai B"})
    assert changed.character == "Vai B"
    with pytest.raises(InvalidCredit):  # a director plays no character
        services.update_credit(played.pk, mode=PRIVATE, changes={"role": CreditRole.DIRECTOR})
    services.update_credit(
        played.pk, mode=PRIVATE, changes={"role": CreditRole.DIRECTOR, "character": ""}
    )
    with pytest.raises(InvalidCredit):
        services.update_credit(played.pk, mode=PRIVATE, changes={"person": actor.pk})
    rev = Entry.objects.get(pk=movie.pk).rev
    services.remove_credit(played.pk, mode=PRIVATE)
    assert not Credit.objects.exists()
    assert Entry.objects.get(pk=movie.pk).rev == rev  # the tombstone is the credit's own


@pytest.mark.django_db
def test_hidden_ends_are_not_found_in_public_mode() -> None:
    story = make_fiction()
    secret = make_person("Người quen CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    hidden_story = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    writer = make_person("Tác giả")
    with pytest.raises(EntryNotFound):
        services.add_credit(story.pk, mode=PUBLIC, person_id=secret.pk, role=CreditRole.AUTHOR)
    with pytest.raises(EntryNotFound):
        services.add_credit(
            hidden_story.pk, mode=PUBLIC, person_id=writer.pk, role=CreditRole.AUTHOR
        )
    hidden = credit(story, secret, CreditRole.AUTHOR)
    with pytest.raises(selectors.CreditNotFound):
        services.update_credit(hidden.pk, mode=PUBLIC, changes={"position": 5})
    with pytest.raises(selectors.CreditNotFound):
        services.remove_credit(hidden.pk, mode=PUBLIC)
    with pytest.raises(EntryNotFound):
        selectors.list_credits(hidden_story.pk, mode=PUBLIC)
    # Both ends visible: PUBLIC mode may add the credit.
    services.add_credit(story.pk, mode=PUBLIC, person_id=writer.pk, role=CreditRole.AUTHOR)


@pytest.mark.django_db
def test_a_new_position_counts_only_the_credits_this_mode_sees() -> None:
    movie = make_film()
    credit(movie, make_person("Bí mật CANARY-PRIVATE", override=Sensitivity.PRIVATE), "actor")
    seen = services.add_credit(
        movie.pk, mode=PUBLIC, person_id=make_person("Công khai").pk, role=CreditRole.ACTOR
    )
    assert seen.position == 1  # a gap would tell PUBLIC mode a hidden credit exists


@pytest.mark.parametrize("with_hidden", [False, True])
@pytest.mark.django_db
def test_public_credit_add_refuses_a_rank_past_the_visible_end(with_hidden: bool) -> None:
    movie = make_film()
    if with_hidden:
        credit(movie, make_person("CANARY-PRIVATE actor", override=Sensitivity.PRIVATE), "actor")
    actor = make_person("Public actor")

    with pytest.raises(services.InvalidCredit):
        services.add_credit(movie.pk, mode=PUBLIC, person_id=actor.pk, role="actor", position=2)


@pytest.mark.django_db
def test_resending_the_shown_rank_writes_nothing_and_a_move_needs_private_mode() -> None:
    movie = make_film()
    credit(movie, make_person("Bí mật CANARY-PRIVATE", override=Sensitivity.PRIVATE), "actor")
    first, second = make_person("A"), make_person("B")
    shown_first = credit(movie, first, CreditRole.ACTOR)  # stored 2, shown 1 in PUBLIC
    credit(movie, second, CreditRole.ACTOR)
    revs = {e.pk: e.rev for e in Entry.objects.filter(pk__in=[movie.pk, first.pk])}
    services.update_credit(shown_first.pk, mode=PUBLIC, changes={"position": 1})
    assert Credit.objects.get(pk=shown_first.pk).position == 2  # not moved before the hidden one
    assert {e.pk: e.rev for e in Entry.objects.filter(pk__in=revs)} == revs  # no write
    with pytest.raises(services.CreditOrderNeedsPrivateMode):
        services.update_credit(shown_first.pk, mode=PUBLIC, changes={"position": 2})
    with pytest.raises(services.CreditOrderNeedsPrivateMode):  # a new one: only at the end
        services.add_credit(
            movie.pk, mode=PUBLIC, person_id=make_person("C").pk, role="actor", position=1
        )
    services.add_credit(
        movie.pk, mode=PUBLIC, person_id=make_person("D").pk, role="actor", position=3
    )
    # PRIVATE mode moves a credit and numbers them again in the new order.
    services.update_credit(shown_first.pk, mode=PRIVATE, changes={"position": 4})
    assert [name for name, _, _ in shown(movie, mode=PRIVATE)] == [
        "Bí mật CANARY-PRIVATE", "B", "D", "A",
    ]  # fmt: skip
    assert [p for _, _, p in shown(movie, mode=PRIVATE)] == [1, 2, 3, 4]
    assert sorted(Credit.objects.values_list("position", flat=True)) == [1, 2, 3, 4]


@pytest.mark.django_db
def test_positions_read_are_ranks_among_the_credits_this_mode_sees() -> None:
    movie = make_film()
    hidden = make_person("Bí mật CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    credit(movie, hidden, CreditRole.ACTOR)  # stored position 1
    credit(movie, make_person("Công khai"), CreditRole.ACTOR)  # stored position 2
    # No gap: a PUBLIC answer of 2 would tell that a hidden credit comes first.
    assert shown(movie, mode=PUBLIC) == [("Công khai", CreditRole.ACTOR, 1)]
    assert [p for _, _, p in shown(movie, mode=PRIVATE)] == [1, 2]


@pytest.mark.django_db
def test_credits_show_only_when_both_ends_do() -> None:
    story, movie = make_fiction("Truyện"), make_film("Phim")
    writer = make_person("Tác giả")
    secret = make_person("Bạn CANARY-PRIVATE", role=PersonRole.ACQUAINTANCE)
    hidden_movie = make_film("Phim CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    credit(story, writer, CreditRole.AUTHOR)
    credit(story, secret, CreditRole.ARTIST)
    credit(movie, secret, CreditRole.ACTOR, character="Vai CANARY-PRIVATE")
    credit(hidden_movie, writer, CreditRole.SCREENWRITER)
    assert shown(story, mode=PUBLIC) == [("Tác giả", CreditRole.AUTHOR, 1)]
    assert shown(movie, mode=PUBLIC) == []
    works = selectors.list_person_works(writer.pk, mode=PUBLIC)
    assert [(w.work.id, w.role) for w in works] == [(story.pk, CreditRole.AUTHOR)]
    assert len(selectors.list_person_works(writer.pk, mode=PRIVATE)) == 2
    with pytest.raises(EntryNotFound):
        selectors.list_person_works(secret.pk, mode=PUBLIC)
    # The list filters by person, through the same rule.
    assert [s.pk for s in fiction.list_fiction(mode=PUBLIC, person_id=writer.pk)] == [story.pk]
    assert list(film.list_film(mode=PUBLIC, person_id=writer.pk)) == []
    assert list(film.list_film(mode=PUBLIC, person_id=secret.pk)) == []
    assert [f.pk for f in film.list_film(mode=PRIVATE, person_id=secret.pk)] == [movie.pk]
    # A trashed end hides the credit too.
    vault.trash_entry(writer.pk, mode=PRIVATE, now=T0)
    assert shown(story, mode=PRIVATE) == [("Bạn CANARY-PRIVATE", CreditRole.ARTIST, 1)]


@pytest.mark.django_db
def test_purging_a_person_or_a_work_removes_its_credits() -> None:
    story, movie, person = make_fiction(), make_film(), make_person()
    credit(story, person, CreditRole.AUTHOR)
    credit(movie, person, CreditRole.DIRECTOR)
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert list(Credit.objects.values_list("work_id", flat=True)) == [movie.pk]
    vault.trash_entry(person.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(person.pk, mode=PRIVATE)
    assert not Credit.objects.exists()


@pytest.mark.django_db
def test_a_person_typed_for_a_hidden_work_is_private() -> None:
    public_story = make_fiction("Truyện")
    hidden_story = make_fiction("Truyện 18+ CANARY-PRIVATE", nsfw=True)
    shown_credit = services.credit_new_person(
        public_story.pk, mode=PUBLIC, now=T0, name=" Tác giả mới ", role=CreditRole.AUTHOR
    )
    hidden_credit = services.credit_new_person(
        hidden_story.pk, mode=PRIVATE, now=T0, name="Tác giả CANARY-PRIVATE",
        role=CreditRole.AUTHOR,
    )  # fmt: skip
    assert selectors.get_person(shown_credit.person_id, mode=PUBLIC).role == PersonRole.CREATOR
    with pytest.raises(EntryNotFound):  # never shown in PUBLIC mode
        selectors.get_person(hidden_credit.person_id, mode=PUBLIC)
    with pytest.raises(InvalidCredit):  # the credit is checked before the person is made
        services.credit_new_person(
            public_story.pk, mode=PRIVATE, now=T0, name="Ai đó", role=CreditRole.ACTOR
        )
    assert Person.objects.count() == 2


# --- property: a credit shows exactly when its work and its person both do ---------------

ends = st.tuples(
    st.booleans(),  # nsfw
    st.sampled_from([None, Sensitivity.PRIVATE, Sensitivity.PUBLIC]),
    st.booleans(),  # trashed
)


@pytest.mark.django_db
@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    work_end=ends,
    person_end=ends,
    role=st.sampled_from(list(PersonRole)),
)
def test_a_credit_shows_exactly_when_both_ends_do(
    work_end: tuple[bool, Sensitivity | None, bool],
    person_end: tuple[bool, Sensitivity | None, bool],
    role: PersonRole,
) -> None:
    Entry.objects.all().delete()
    nsfw, override, work_trashed = work_end
    movie = make_film("Phim CANARY-PRIVATE", nsfw=nsfw, override=override)
    p_nsfw, p_override, person_trashed = person_end
    if role == PersonRole.ME and p_override is Sensitivity.PUBLIC:
        p_override = None  # "Chính tôi" may never be pinned PUBLIC
    person = make_person("Người CANARY-PRIVATE", role=role, nsfw=p_nsfw, override=p_override)
    made = credit(movie, person, CreditRole.ACTOR, character="Vai CANARY-PRIVATE")
    for entry, trashed in ((movie, work_trashed), (person, person_trashed)):
        if trashed:
            vault.trash_entry(entry.pk, mode=PRIVATE, now=T0)

    def public(nsfw: bool, override: Sensitivity | None, default: bool) -> bool:
        return not nsfw and (override is Sensitivity.PUBLIC or (override is None and default))

    expected = (
        not work_trashed
        and not person_trashed
        and public(nsfw, override, True)
        and public(p_nsfw, p_override, role in (PersonRole.CREATOR, PersonRole.PUBLIC_FIGURE))
    )
    seen = Credit.objects.filter(pk__in=[c.id for c in _public_credits(movie, person)])
    assert seen.filter(pk=made.pk).exists() is expected


def _public_credits(movie: Entry, person: Person) -> list[selectors.CreditView]:
    """Every credit PUBLIC mode sees from either end (a hidden end answers nothing)."""
    found: list[selectors.CreditView] = []
    with contextlib.suppress(EntryNotFound):
        found += selectors.list_credits(movie.pk, mode=PUBLIC)
    with contextlib.suppress(EntryNotFound):
        found += selectors.list_person_works(person.pk, mode=PUBLIC)
    return found
