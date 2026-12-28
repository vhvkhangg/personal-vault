"""What PUBLIC mode may see of films and their episodes
(docs/modules/film.md, docs/modules/work-parts.md → Privacy)."""

from __future__ import annotations

import re
from contextlib import suppress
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
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client

PRIVATE = PrivacyMode.PRIVATE
PUBLIC = PrivacyMode.PUBLIC


def hidden_film_with_episodes() -> tuple[Film, list[Episode]]:
    film = make_film("Riêng CANARY-PRIVATE", nsfw=True)
    episodes = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=2)
    services.update_episode(
        episodes[0].pk,
        mode=PRIVATE,
        changes={
            "title": "CANARY-PRIVATE tập",
            "note": "CANARY-PRIVATE ghi chú",
            "summary": "CANARY-PRIVATE tóm tắt",
        },
    )
    return film, list(Episode.objects.filter(film=film))


@pytest.mark.django_db
def test_public_mode_sees_every_film_but_the_nsfw_ones() -> None:
    shown = make_film("Thường")
    make_film("Riêng CANARY-PRIVATE", nsfw=True)
    assert [f.pk for f in selectors.list_film(mode=PUBLIC)] == [shown.pk]
    assert len(selectors.list_film(mode=PRIVATE)) == 2


@pytest.mark.django_db
def test_hidden_films_look_missing_everywhere() -> None:
    hidden, _ = hidden_film_with_episodes()
    missing = new_id()
    for film_id in (hidden.pk, missing):
        with pytest.raises(EntryNotFound):
            selectors.get_film(film_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.list_episodes(film_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.marked_episodes(film_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            selectors.episodes_by_season(film_id, mode=PUBLIC)
        with pytest.raises(EntryNotFound):
            services.check_episode_unique(film_id, mode=PUBLIC, season=1, number=1)
        with pytest.raises(EntryNotFound):
            services.update_film(film_id, mode=PUBLIC, now=T0, changes={"review": "Lộ"})
        with pytest.raises(EntryNotFound):
            services.add_episodes(film_id, mode=PUBLIC, season=1, first=3, last=4)
    hidden.refresh_from_db()
    assert hidden.review == ""
    assert Episode.objects.filter(film=hidden).count() == 2

    # Admin list filter for a hidden film vs a missing film shows identical output and no canary.
    client = make_owner_client()
    hidden_page = client.get(f"/admin/film/episode/?film={hidden.pk}").content.decode()
    missing_page = client.get(f"/admin/film/episode/?film={missing}").content.decode()
    assert "CANARY-PRIVATE" not in hidden_page
    csrf = re.compile(r'name="csrfmiddlewaretoken" value="[^"]+"')
    assert csrf.sub("", hidden_page).replace(str(hidden.pk), str(missing)) == csrf.sub(
        "", missing_page
    )


@pytest.mark.django_db
def test_episodes_of_a_hidden_film_look_missing() -> None:
    _, episodes = hidden_film_with_episodes()
    target = episodes[0]
    title_before, rev_before = target.title, target.rev
    for episode_id in (target.pk, new_id()):
        with pytest.raises(NotFoundError):
            selectors.get_episode(episode_id, mode=PUBLIC)
        with pytest.raises(NotFoundError):
            services.update_episode(episode_id, mode=PUBLIC, changes={"title": "Lộ CANARY-PRIVATE"})
        with pytest.raises(NotFoundError):
            services.remove_episode(episode_id, mode=PUBLIC)
    target.refresh_from_db()
    assert Episode.objects.filter(pk=target.pk).exists()
    assert (target.title, target.rev) == (title_before, rev_before)


@pytest.mark.django_db
def test_episodes_of_a_trashed_film_look_missing_in_both_modes() -> None:
    film = make_film()
    [episode] = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=1)
    vault.trash_entry(film.pk, mode=PRIVATE, now=T0)
    for mode in (PUBLIC, PRIVATE):
        with pytest.raises(NotFoundError):
            selectors.get_episode(episode.pk, mode=mode)
        with pytest.raises(NotFoundError):
            services.update_episode(episode.pk, mode=mode, changes={"title": "Đổi"})
        with pytest.raises(NotFoundError):
            services.remove_episode(episode.pk, mode=mode)
        with pytest.raises(EntryNotFound):
            selectors.list_episodes(film.pk, mode=mode)
        with pytest.raises(EntryNotFound):
            selectors.marked_episodes(film.pk, mode=mode)
        with pytest.raises(EntryNotFound):
            selectors.episodes_by_season(film.pk, mode=mode)
        with pytest.raises(EntryNotFound):
            services.update_film(film.pk, mode=mode, now=T0, changes={"review": "Đổi"})
        with pytest.raises(EntryNotFound):
            services.add_episodes(film.pk, mode=mode, season=1, first=2, last=2)
    film.refresh_from_db()
    episode.refresh_from_db()
    assert (film.review, episode.title, Episode.objects.filter(film=film).count()) == ("", "", 1)


@pytest.mark.django_db
def test_public_mode_can_edit_episodes_of_a_public_film() -> None:
    film = make_film()
    [ep1, _] = services.add_episodes(film.pk, mode=PUBLIC, season=1, first=1, last=2)
    renamed = services.update_episode(
        ep1.pk, mode=PUBLIC, changes={"title": "Mở đầu", "note": "Hay"}
    )
    counted = selectors.get_film(film.pk, mode=PUBLIC)
    assert (
        renamed.title,
        renamed.marked,
        counted.episode_count,  # type: ignore[attr-defined]  # selector annotation
        counted.season_count,  # type: ignore[attr-defined]  # selector annotation
    ) == ("Mở đầu", True, 2, 1)


# --- property: the PUBLIC list is the list without hidden entries -------------------

specs = st.lists(
    st.tuples(
        st.booleans(),  # nsfw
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
    specs: list[tuple[bool, FilmFormat, FilmStyle]],
    style: FilmStyle | None,
) -> None:
    Entry.objects.all().delete()
    for number, (nsfw, fmt, film_style) in enumerate(specs):
        name = f"Phim {number} CANARY-PRIVATE" if nsfw else f"Phim {number}"
        make_film(name, format=fmt, style=film_style, nsfw=nsfw)

    def listed(mode: PrivacyMode) -> list[UUID]:
        return [f.pk for f in selectors.list_film(mode=mode, style=style)]

    public = listed(PUBLIC)
    Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk")).delete()
    assert public == listed(PRIVATE)
    assert all(Film.objects.filter(pk=pk).exists() for pk in public)


episode_specs = st.lists(
    st.tuples(
        st.booleans(),  # nsfw
        st.booleans(),  # trashed
        st.integers(min_value=0, max_value=3),  # episode count
    ),
    max_size=6,
)


@pytest.mark.django_db
@settings(
    max_examples=25, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(specs=episode_specs)
def test_public_episode_reads_equal_reads_without_hidden_films(
    specs: list[tuple[bool, bool, int]],
) -> None:
    Entry.objects.all().delete()
    films: list[UUID] = []
    for index, (nsfw, trashed, count) in enumerate(specs):
        title = f"Phim {index} CANARY-PRIVATE" if nsfw else f"Phim {index}"
        film = make_film(title, nsfw=nsfw)
        films.append(film.pk)
        if count:
            added = services.add_episodes(film.pk, mode=PRIVATE, season=1, first=1, last=count)
            services.update_episode(
                added[0].pk,
                mode=PRIVATE,
                changes={
                    "title": f"Tập 1{' CANARY-PRIVATE' if nsfw else ''}",
                    "note": f"Ghi chú{' CANARY-PRIVATE' if nsfw else ''}",
                },
            )
        if trashed:
            vault.trash_entry(film.pk, mode=PRIVATE, now=T0)

    def snapshot_reads(
        mode: PrivacyMode,
    ) -> tuple[
        list[UUID],
        dict[UUID, list[UUID]],
        dict[UUID, list[UUID]],
        dict[UUID, list[selectors.SeasonSummary]],
    ]:
        rows = [e.pk for e in selectors.list_episode_rows(mode=mode)]
        per_film: dict[UUID, list[UUID]] = {}
        marked: dict[UUID, list[UUID]] = {}
        seasons: dict[UUID, list[selectors.SeasonSummary]] = {}
        for fid in films:
            with suppress(EntryNotFound):
                per_film[fid] = [e.pk for e in selectors.list_episodes(fid, mode=mode)]
                marked[fid] = [e.pk for e in selectors.marked_episodes(fid, mode=mode)]
                seasons[fid] = selectors.episodes_by_season(fid, mode=mode)
        return rows, per_film, marked, seasons

    public_state = snapshot_reads(PUBLIC)
    Entry.objects.exclude(pk__in=visible(Entry.objects.all(), mode=PUBLIC).values("pk")).delete()
    assert public_state == snapshot_reads(PRIVATE)
    assert all(Episode.objects.filter(pk=pk).exists() for pk in public_state[0])
