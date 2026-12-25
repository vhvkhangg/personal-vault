"""The episode list: add, mark watched, up to, remove, counts (docs/modules/film.md)."""

import unicodedata
from datetime import UTC, date, datetime
from uuid import UUID

import pytest

from apps.film import selectors, services
from apps.film.models import Episode
from apps.film.tests.factories import T0, make_film
from shared.privacy import PrivacyMode

PRIVATE = PrivacyMode.PRIVATE
# 2026-06-01 20:00 UTC is already 2026-06-02 in Vietnam: "today" is the owner's day.
EVENING = datetime(2026, 6, 1, 20, 0, tzinfo=UTC)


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
def test_marking_watched_sets_today_in_vietnam_and_unmarking_clears_it() -> None:
    film = make_film()
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=2)
    first, second = selectors.list_episodes(film.pk, mode=PRIVATE)
    marked = services.update_episode(first.pk, mode=PRIVATE, now=EVENING, changes={"watched": True})
    assert (marked.watched, marked.watched_on) == (True, date(2026, 6, 2))
    dated = services.update_episode(
        second.pk,
        mode=PRIVATE,
        now=EVENING,
        changes={"watched": True, "watched_on": date(2026, 5, 1), "title": " Mở đầu "},
    )
    assert (dated.watched_on, dated.title) == (date(2026, 5, 1), "Mở đầu")
    nfd_title = {"title": unicodedata.normalize("NFD", "Kết")}
    renamed = services.update_episode(second.pk, mode=PRIVATE, now=EVENING, changes=nfd_title)
    assert renamed.title == unicodedata.normalize("NFC", "Kết")
    cleared = services.update_episode(
        first.pk, mode=PRIVATE, now=EVENING, changes={"watched": False}
    )
    assert (cleared.watched, cleared.watched_on) == (False, None)
    with pytest.raises(services.InvalidEpisodeValue):
        services.update_episode(first.pk, mode=PRIVATE, now=EVENING, changes={"number": 9})


@pytest.mark.django_db
def test_watched_up_to_covers_earlier_seasons_and_keeps_dates() -> None:
    film = make_film()
    for season in (1, 2):
        services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=season, first=1, last=3)
    early = selectors.list_episodes(film.pk, mode=PRIVATE).first()
    assert early is not None
    services.update_episode(
        early.pk, mode=PRIVATE, now=T0, changes={"watched": True, "watched_on": date(2026, 1, 1)}
    )
    services.mark_watched_up_to(film.pk, mode=PRIVATE, now=EVENING, season=2, number=2)
    watched = [
        (e.season, e.number, e.watched, e.watched_on)
        for e in selectors.list_episodes(film.pk, mode=PRIVATE)
    ]
    assert watched == [
        (1, 1, True, date(2026, 1, 1)),
        (1, 2, True, None),
        (1, 3, True, None),
        (2, 1, True, None),
        (2, 2, True, None),
        (2, 3, False, None),
    ]


@pytest.mark.django_db
def test_watched_up_to_with_a_date_dates_newly_marked_and_keeps_undated() -> None:
    film = make_film()
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=4)
    first = selectors.list_episodes(film.pk, mode=PRIVATE).first()
    assert first is not None
    services.update_episode(
        first.pk, mode=PRIVATE, now=T0, changes={"watched": True, "watched_on": None}
    )
    day = date(2026, 12, 20)
    services.mark_watched_up_to(
        film.pk, mode=PRIVATE, now=EVENING, season=1, number=3, watched_on=day
    )
    watched = [
        (e.number, e.watched, e.watched_on) for e in selectors.list_episodes(film.pk, mode=PRIVATE)
    ]
    assert watched == [
        (1, True, None),
        (2, True, day),
        (3, True, day),
        (4, False, None),
    ]


@pytest.mark.django_db
def test_unknown_watch_date_rules_on_single_episode() -> None:
    film = make_film()
    [ep1, ep2, ep3] = services.add_episodes(
        film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=3
    )

    # Mark unwatched episode watched with explicit None: watched, no date.
    undated = services.update_episode(
        ep1.pk, mode=PRIVATE, now=EVENING, changes={"watched": True, "watched_on": None}
    )
    assert (undated.watched, undated.watched_on) == (True, None)

    # Renaming or resending watched=True on an undated watched episode keeps no date.
    renamed = services.update_episode(
        ep1.pk, mode=PRIVATE, now=EVENING, changes={"title": "Không rõ ngày"}
    )
    assert (renamed.watched, renamed.watched_on, renamed.title) == (True, None, "Không rõ ngày")
    reticked = services.update_episode(ep1.pk, mode=PRIVATE, now=EVENING, changes={"watched": True})
    assert (reticked.watched, reticked.watched_on) == (True, None)

    # Unmarking an undated episode, then ticking it with no date key sets today.
    unmarked = services.update_episode(
        ep1.pk, mode=PRIVATE, now=EVENING, changes={"watched": False}
    )
    assert (unmarked.watched, unmarked.watched_on) == (False, None)
    ticked_again = services.update_episode(
        ep1.pk, mode=PRIVATE, now=EVENING, changes={"watched": True}
    )
    assert (ticked_again.watched, ticked_again.watched_on) == (True, date(2026, 6, 2))

    # Clearing watched_on on a dated episode leaves it watched with no date; resending
    # watched=True on a dated episode keeps its date.
    day = date(2026, 5, 1)
    services.update_episode(
        ep2.pk, mode=PRIVATE, now=T0, changes={"watched": True, "watched_on": day}
    )
    kept = services.update_episode(ep2.pk, mode=PRIVATE, now=EVENING, changes={"watched": True})
    assert (kept.watched, kept.watched_on) == (True, day)
    emptied = services.update_episode(
        ep2.pk, mode=PRIVATE, now=EVENING, changes={"watched_on": None}
    )
    assert (emptied.watched, emptied.watched_on) == (True, None)

    # Setting a date on an unwatched episode is refused and writes nothing.
    rev_before = selectors.get_film(film.pk, mode=PRIVATE).rev
    with pytest.raises(services.InvalidEpisodeValue):
        services.update_episode(ep3.pk, mode=PRIVATE, now=EVENING, changes={"watched_on": day})
    with pytest.raises(services.InvalidEpisodeValue):
        services.update_episode(
            ep3.pk, mode=PRIVATE, now=EVENING, changes={"watched": False, "watched_on": day}
        )
    ep3.refresh_from_db()
    assert (ep3.watched, ep3.watched_on) == (False, None)
    assert selectors.get_film(film.pk, mode=PRIVATE).rev == rev_before


@pytest.mark.django_db
def test_counts_come_from_the_list() -> None:
    film = make_film()
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=1, first=1, last=4)
    services.add_episodes(film.pk, mode=PRIVATE, now=T0, season=2, first=1, last=2)
    services.mark_watched_up_to(film.pk, mode=PRIVATE, now=T0, season=1, number=3)
    last = selectors.list_episodes(film.pk, mode=PRIVATE).last()
    assert last is not None
    services.remove_episode(last.pk, mode=PRIVATE, now=T0)
    counted = selectors.get_film(film.pk, mode=PRIVATE)
    assert (counted.episode_count, counted.season_count, counted.watched_count) == (5, 2, 3)  # type: ignore[attr-defined]
    movie = selectors.get_film(make_film("Phim lẻ").pk, mode=PRIVATE)
    assert (movie.episode_count, movie.season_count, movie.watched_count) == (0, 0, 0)  # type: ignore[attr-defined]
