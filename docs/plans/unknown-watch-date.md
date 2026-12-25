# Plan: unknown watch date (`film`)

**Goal**: an episode can be watched with no date; the app never makes a date up. Spec, read first:
`docs/modules/film.md` → Unknown watch date (its Rules decide), then Use cases.
No migration, no model change, no new dependency, no change to sync, export or privacy rules.
A test that seems to need one of these: stop and report.

## Code (`backend/apps/film/`)
- `services.py`
  - `_episode_values`: today (`timezone.localdate(now)`) only when `episode.watched` is False, the
    new `watched` is True and `"watched_on"` is not a key of `changes`. In every other watched
    case the date is the one given, or the episode's own, `None` included. Unwatched: unchanged.
    Correct the docstring.
  - `mark_watched_up_to(..., season: int, number: int, watched_on: date | None = None)`: the
    `update` writes `watched_on` as given. Still only rows with `watched=False`. Correct the docstring.
- `schemas.py`: `WatchedUpToIn.watched_on: date | None = None`. `EpisodePatch` stays: `api.py`
  already sends only the keys that came (`exclude_unset=True`).
- `api.py` → `mark_watched_up_to`: pass `payload.watched_on`.
- `selectors.py`: `SeasonSummary` gains `undated: int`; `episodes_by_season` counts
  `watched=True, watched_on__isnull=True` in the same query.
- `admin.py` → `FilmAdmin.episodes`: "Mùa {}: {} tập, đã xem {}" as now, followed by
  " ({} tập không rõ ngày)" only when `undated` is not 0. Keep `format_html` escaping.

## Tests first (existing files, their style)
`tests/test_episodes.py`
- a tick with no date key gives today in Vietnam (exists; keep);
- `watched: True, watched_on: None` on an unwatched episode: watched, no date;
- `watched_on: None` on a dated episode: still watched, no date;
- on a watched episode with no date, a new title, and `watched: True` sent again: still no date;
- on a watched episode with a date, `watched: True` sent again: the date stays;
- unmark an undated episode, then tick it: today;
- a date on an unwatched episode is refused (`InvalidEpisodeValue`), nothing written;
- up to N without a date, across seasons: newly marked ones have no date; one dated before
  keeps its date (change `test_watched_up_to_covers_earlier_seasons_and_keeps_dates`);
- up to N with a date: newly marked ones get it; one watched before with no date stays without.
`tests/test_film_api.py`
- PATCH `{"watched": true, "watched_on": null}` answers `watched` true, `watched_on` null; PATCH
  `{"watched": true}` answers a date;
- POST watched-up-to without a date, then with `"watched_on": "2026-12-20"` for later episodes:
  read back from the episode list; a text that is not a date answers 422.
`tests/test_film_admin.py`
- "Mùa 1: 4 tập, đã xem 3 (2 tập không rõ ngày)" with one dated and two undated; the plain line,
  without "không rõ ngày", when every watched one has a date (the existing test marks with a date).
`backend/apps/sync/tests/`: one test, with the two-machine helpers there (`laptop.py`; see
`test_take_back_page.py`): an episode watched with no date arrives watched with no date.

## Checks to run
`uv run pytest backend/apps/film backend/tests/test_outbox_complete.py`, the sync test file
touched, then `uv run python scripts/check.py --fast`.

## Done when
Every rule of the spec section has a passing test, no test was weakened, and the diff touches only
`backend/apps/film/` and one file of `backend/apps/sync/tests/`.
