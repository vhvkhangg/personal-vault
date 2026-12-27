"""The episode list: add, rename, remove, counts (docs/modules/film.md)."""

import unicodedata
from datetime import timedelta
from uuid import UUID

import pytest

from apps.film import selectors, services
from apps.film.models import Episode
from apps.film.tests.factories import T0, make_film
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE


def numbers(film_id: UUID) -> list[tuple[int, int]]:
    return [(e.season, e.number) for e in selectors.list_episodes(film_id, mode=PRIVATE)]


@pytest.mark.django_db
def test_adding_a_range_skips_existing_episodes_and_stamps_the_film() -> None:
    film = make_film()
    rev = film.rev
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=3)
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=2, last=5)
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=2, first=1, last=2)
    assert numbers(film.pk) == [(1, 1), (1, 2), (1, 3), (1, 4), (1, 5), (2, 1), (2, 2)]
    film.refresh_from_db()
    assert film.rev != rev


@pytest.mark.parametrize(
    ("season", "first", "last"), [(1, 0, 3), (1, 5, 2), (1, 1, 501), (0, 1, 2)]
)
@pytest.mark.django_db
def test_bad_ranges_are_refused(season: int, first: int, last: int) -> None:
    film = make_film()
    with pytest.raises(services.InvalidEpisodeRange):
        services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=season, first=first, last=last)
    assert not Episode.objects.exists()


@pytest.mark.django_db
def test_renaming_an_episode_normalises_checks_length_and_refuses_unknown_keys() -> None:
    film = make_film()
    [first, second] = services.add_episodes(
        film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=2
    )
    renamed = services.update_episode(
        first.pk, mode=PRIVATE, now=T0 + timedelta(hours=1), changes={"title": " Mở đầu "}
    )
    assert renamed.title == "Mở đầu"
    nfd_title = {"title": unicodedata.normalize("NFD", "Kết")}
    nfc = services.update_episode(
        second.pk, mode=PRIVATE, now=T0 + timedelta(hours=1), changes=nfd_title
    )
    assert nfc.title == unicodedata.normalize("NFC", "Kết")

    # 200 characters pass; resending the same title writes nothing.
    exact_200 = "a" * 200
    long_ok = services.update_episode(
        first.pk, mode=PRIVATE, now=T0 + timedelta(hours=2), changes={"title": f" {exact_200} "}
    )
    assert long_ok.title == exact_200
    film.refresh_from_db()
    rev = film.rev
    services.update_episode(
        first.pk, mode=PRIVATE, now=T0 + timedelta(hours=3), changes={"title": exact_200}
    )
    film.refresh_from_db()
    assert film.rev == rev

    # 201 characters, non-string, and unknown keys (watched, watched_on, number) are refused.
    for bad in (
        {"title": "a" * 201},
        {"title": None},
        {"watched": True},
        {"watched_on": None},
        {"title": "Hợp lệ", "watched": True},
        {"number": 9},
    ):
        with pytest.raises(services.InvalidEpisodeValue) as raised:
            services.update_episode(first.pk, mode=PRIVATE, now=T0, changes=bad)
        assert raised.value.public_message == "Tên tập tối đa 200 ký tự."
    first.refresh_from_db()
    film.refresh_from_db()
    assert (first.title, film.rev) == (exact_200, rev)


@pytest.mark.django_db
def test_counts_come_from_the_list() -> None:
    film = make_film()
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=4)
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=2, first=1, last=2)
    last = selectors.list_episodes(film.pk, mode=PRIVATE).last()
    assert last is not None
    services.remove_episode(last.pk, mode=PRIVATE, now=T0)
    counted = selectors.get_film(film.pk, mode=PRIVATE)
    assert (
        counted.episode_count,  # type: ignore[attr-defined]  # selector annotation
        counted.season_count,  # type: ignore[attr-defined]  # selector annotation
    ) == (5, 2)
    assert not hasattr(counted, "watched_count")
    assert selectors.episodes_by_season(film.pk, mode=PRIVATE) == [
        selectors.SeasonSummary(season=1, episodes=4),
        selectors.SeasonSummary(season=2, episodes=1),
    ]
    movie = selectors.get_film(make_film("Phim lẻ").pk, mode=PRIVATE)
    assert (
        movie.episode_count,  # type: ignore[attr-defined]  # selector annotation
        movie.season_count,  # type: ignore[attr-defined]  # selector annotation
    ) == (0, 0)
    assert selectors.episodes_by_season(movie.pk, mode=PRIVATE) == []
