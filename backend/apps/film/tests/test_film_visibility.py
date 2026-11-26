"""What PUBLIC mode may see of films and their episodes (docs/modules/film.md → Privacy)."""

from uuid import UUID

import pytest
from hypothesis import HealthCheck, given, settings
from hypothesis import strategies as st

from apps.film import selectors, services
from apps.film.models import Episode, Film, FilmFormat, FilmStyle
from apps.film.tests.factories import T0, make_film
from apps.vault import services as vault
from apps.vault.models import Entry
from apps.vault.selectors import EntryNotFound, NotFoundError, visible
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def hidden_film_with_episodes() -> tuple[Film, list[Episode]]:
    film = make_film("Riêng CANARY-PRIVATE", nsfw=True)
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=2)
    return film, list(Episode.objects.filter(film=film))


@pytest.mark.django_db
def test_public_mode_sees_only_public_films() -> None:
    shown = make_film("Công khai")
    make_film("Riêng CANARY-PRIVATE", nsfw=True)
    make_film("Ghi đè CANARY-PRIVATE", override=Sensitivity.PRIVATE)
    assert [f.pk for f in selectors.list_film(mode=PUBLIC)] == [shown.pk]
    assert len(selectors.list_film(mode=PRIVATE)) == 3


@pytest.mark.django_db
def test_hidden_films_look_missing_everywhere() -> None:
    hidden, _ = hidden_film_with_episodes()
    for film_id in (hidden.pk, new_id()):
        with pytest.raises(EntryNotFound):
            selectors.get_film(film_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.list_episodes(film_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            services.update_film(film_id, mode=PUBLIC, now=T0, changes={"progress": "1"})
        with pytest.raises(EntryNotFound):
            services.add_episodes(film_id, mode=PUBLIC, now=T0, season=1, first=3, last=4)
        with pytest.raises(EntryNotFound):
            services.mark_watched_up_to(film_id, mode=PUBLIC, now=T0, season=1, number=2)
    assert Episode.objects.filter(film=hidden, watched=False).count() == 2


@pytest.mark.django_db
def test_episodes_of_a_hidden_film_look_missing() -> None:
    _, episodes = hidden_film_with_episodes()
    for episode_id in (episodes[0].pk, new_id()):
        with pytest.raises(NotFoundError):
            selectors.get_episode(episode_id, mode=PUBLIC)
        with pytest.raises(NotFoundError):
            services.update_episode(
                episode_id, mode=PUBLIC, now=T0, changes={"title": "Lộ CANARY-PRIVATE"}
            )
        with pytest.raises(NotFoundError):
            services.remove_episode(episode_id, mode=PUBLIC, now=T0)
    assert Episode.objects.filter(title="").count() == 2


@pytest.mark.django_db
def test_episodes_of_a_trashed_film_look_missing_in_both_modes() -> None:
    film = make_film()
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=1)
    episode = Episode.objects.get()
    vault.trash_entry(film.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE):
        with pytest.raises(NotFoundError):
            selectors.get_episode(episode.pk, mode=mode)
        with pytest.raises(NotFoundError):
            services.update_episode(episode.pk, mode=mode, now=T0, changes={"watched": True})
        with pytest.raises(NotFoundError):
            services.remove_episode(episode.pk, mode=mode, now=T0)
        with pytest.raises(EntryNotFound):
            selectors.list_episodes(film.pk, mode=mode)
        with pytest.raises(EntryNotFound):
            services.add_episodes(film.pk, mode=mode, now=T0, season=1, first=2, last=2)
        with pytest.raises(EntryNotFound):
            services.mark_watched_up_to(film.pk, mode=mode, now=T0, season=1, number=1)
    assert Episode.objects.filter(film=film).count() == 1


@pytest.mark.django_db
def test_public_mode_can_tick_episodes_of_a_public_film() -> None:
    film = make_film()
    services.add_episodes(film.pk, mode=PUBLIC, now=T0, season=1, first=1, last=2)
    services.mark_watched_up_to(film.pk, mode=PUBLIC, now=T0, season=1, number=1)
    counted = selectors.get_film(film.pk, mode=PUBLIC)
    assert (counted.episode_count, counted.watched_count) == (2, 1)  # type: ignore[attr-defined]


# --- property: the PUBLIC list is the list without hidden entries -------------------

specs = st.lists(
    st.tuples(
        st.booleans(),  # nsfw
        st.sampled_from([None, Sensitivity.PUBLIC, Sensitivity.PRIVATE]),
        st.sampled_from([FilmFormat.MOVIE, FilmFormat.SERIES]),
        st.sampled_from([FilmStyle.LIVE_ACTION, FilmStyle.ANIMATION]),
    ),
    max_size=8,
)


@pytest.mark.django_db
@settings(
    max_examples=30, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=specs, style=st.sampled_from([None, FilmStyle.ANIMATION]))
def test_public_list_equals_the_list_without_hidden_films(
    specs: list[tuple[bool, Sensitivity | None, FilmFormat, FilmStyle]],
    style: FilmStyle | None,
) -> None:
    Entry.objects.all().delete()
    for number, (nsfw, override, fmt, film_style) in enumerate(specs):
        name = f"Phim {number} CANARY-PRIVATE" if nsfw or override else f"Phim {number}"
        make_film(name, format=fmt, style=film_style, nsfw=nsfw, override=override)

    def listed(mode: PrivacyMode) -> list[UUID]:
        return [f.pk for f in selectors.list_film(mode=mode, style=style)]

    public = listed(PUBLIC)
    Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk")).delete()
    assert public == listed(PRIVATE)
    assert all(Film.objects.filter(pk=pk).exists() for pk in public)
