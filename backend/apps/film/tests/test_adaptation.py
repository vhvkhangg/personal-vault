"""A film adapted from a story, "Chuyển thể từ" (docs/modules/people.md → Slice 5)."""

from __future__ import annotations

from uuid import UUID

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.film import selectors, services
from apps.film.models import Film, FilmFormat, FilmStyle
from apps.film.services import InvalidFilmValue
from apps.film.tests.factories import T0, make_film
from apps.people.tests.factories import make_person
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from apps.vault.selectors import EntryNotFound
from shared.privacy import PrivacyMode

PUBLIC, PRIVATE = PrivacyMode.PUBLIC, PrivacyMode.PRIVATE


def adapt(film: Film, source: object, *, mode: PrivacyMode = PRIVATE) -> Film:
    return services.update_film(film.pk, mode=mode, now=T0, changes={"adapted_from": source})


def source_of(film: Film, *, mode: PrivacyMode) -> object:
    return getattr(selectors.get_film(film.pk, mode=mode), selectors.SOURCE, None)


@pytest.mark.django_db
def test_a_film_points_to_the_story_it_was_adapted_from() -> None:
    story, movie = make_fiction("Truyện gốc"), make_film("Phim")
    adapt(movie, story.pk)
    assert source_of(movie, mode=PUBLIC) == story.pk
    shown = selectors.get_film(movie.pk, mode=PUBLIC)
    assert getattr(shown, selectors.SOURCE_NAME) == "Truyện gốc"
    adapt(movie, None)
    assert source_of(movie, mode=PRIVATE) is None


@pytest.mark.django_db
def test_the_source_is_always_a_story_this_mode_sees() -> None:
    movie, other = make_film(), make_film("Phim khác")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    with pytest.raises(EntryNotFound):
        adapt(movie, other.pk)  # a film is not a story
    with pytest.raises(EntryNotFound):
        adapt(movie, make_person().pk)
    with pytest.raises(EntryNotFound):  # PUBLIC mode never sets a hidden source
        services.create_film(
            mode=PUBLIC, now=T0, names=[vault.NewName("Mới", NameLanguage.VI)],
            format=FilmFormat.MOVIE, style=FilmStyle.LIVE_ACTION, adapted_from=hidden.pk,
        )  # fmt: skip
    with pytest.raises(InvalidFilmValue):
        adapt(movie, "not an id")


@pytest.mark.django_db
def test_the_source_changes_without_the_pin_unless_the_present_one_is_nsfw() -> None:
    story, other, movie = make_fiction("Truyện"), make_fiction("Truyện khác"), make_film()
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    for wanted in (story.pk, other.pk, None, story.pk):
        adapt(movie, wanted, mode=PUBLIC)
        assert Film.objects.get(pk=movie.pk).adapted_from_id == wanted
    with pytest.raises(EntryNotFound):  # a hidden story is no choice
        adapt(movie, hidden.pk, mode=PUBLIC)
    hidden_film = make_film("Phim chuyển thể")
    adapt(hidden_film, hidden.pk)
    before = Film.objects.get(pk=hidden_film.pk).rev
    adapt(hidden_film, None, mode=PUBLIC)  # PUBLIC sees no source: None changes nothing
    with pytest.raises(vault.LinkedToNsfw):
        adapt(hidden_film, story.pk, mode=PUBLIC)
    assert Film.objects.get(pk=hidden_film.pk).adapted_from_id == hidden.pk
    assert Film.objects.get(pk=hidden_film.pk).rev == before
    adapt(hidden_film, story.pk)
    assert Film.objects.get(pk=hidden_film.pk).adapted_from_id == story.pk


@pytest.mark.django_db
def test_a_hidden_or_trashed_source_vanishes_with_its_filter_hit() -> None:
    story = make_fiction("Truyện")
    hidden = make_fiction("Truyện CANARY-PRIVATE", nsfw=True)
    plain, from_story, from_hidden = make_film("Gốc"), make_film("Từ truyện"), make_film("Ẩn")
    adapt(from_story, story.pk)
    adapt(from_hidden, hidden.pk)

    def adapted(value: bool, *, mode: PrivacyMode) -> set[UUID]:
        return {f.pk for f in selectors.list_film(mode=mode, adapted=value)}

    assert adapted(True, mode=PUBLIC) == {from_story.pk}
    assert adapted(False, mode=PUBLIC) == {plain.pk, from_hidden.pk}
    assert adapted(True, mode=PRIVATE) == {from_story.pk, from_hidden.pk}
    assert source_of(from_hidden, mode=PUBLIC) is None
    # The films made from a story, through the same rule.
    assert [f.pk for f in selectors.list_film(mode=PUBLIC, source_id=story.pk)] == [from_story.pk]
    assert list(selectors.list_film(mode=PUBLIC, source_id=hidden.pk)) == []
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    assert source_of(from_story, mode=PRIVATE) is None
    vault.restore_entry(story.pk, mode=PRIVATE, now=T0)
    assert source_of(from_story, mode=PRIVATE) == story.pk  # kept while in the trash


@pytest.mark.django_db
def test_purging_the_story_clears_the_source() -> None:
    story, movie = make_fiction(), make_film()
    adapt(movie, story.pk)
    vault.trash_entry(story.pk, mode=PRIVATE, now=T0)
    vault.purge_entry(story.pk, mode=PRIVATE)
    assert Film.objects.get(pk=movie.pk).adapted_from_id is None
