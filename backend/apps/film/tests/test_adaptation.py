"""A film adapted from a story, "Chuyển thể từ" (docs/modules/people.md → Slice 5)."""

from __future__ import annotations

from uuid import UUID

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.film import selectors, services
from apps.film.models import Film, FilmFormat, FilmStyle
from apps.film.services import InvalidFilmValue, SourceChangeNeedsPrivateMode
from apps.film.tests.factories import T0, make_film
from apps.people.tests.factories import make_person
from apps.vault import services as vault
from apps.vault.models import NameLanguage
from apps.vault.selectors import EntryNotFound
from shared.privacy import PrivacyMode, Sensitivity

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
def test_changing_the_source_needs_private_mode() -> None:
    story, movie = make_fiction("Truyện"), make_film()
    hidden = make_fiction("Truyện CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    with pytest.raises(SourceChangeNeedsPrivateMode):
        adapt(movie, story.pk, mode=PUBLIC)
    adapt(movie, story.pk)
    adapt(movie, story.pk, mode=PUBLIC)  # resending what is shown writes nothing
    hidden_film = make_film("Phim chuyển thể")
    adapt(hidden_film, hidden.pk)
    before = Film.objects.get(pk=hidden_film.pk).rev
    adapt(hidden_film, None, mode=PUBLIC)  # PUBLIC sees no source: None changes nothing
    assert Film.objects.get(pk=hidden_film.pk).adapted_from_id == hidden.pk
    assert Film.objects.get(pk=hidden_film.pk).rev == before
    # The same answer whether a hidden source exists or not.
    with pytest.raises(SourceChangeNeedsPrivateMode):
        adapt(hidden_film, story.pk, mode=PUBLIC)
    with pytest.raises(SourceChangeNeedsPrivateMode):
        adapt(make_film("Phim trống"), story.pk, mode=PUBLIC)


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
