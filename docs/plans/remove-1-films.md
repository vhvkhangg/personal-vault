# Plan: films without watched marks, progress and runs

**Goal**: a film keeps its status, rating, review and episode list; watched marks and dates, "Tiến độ" and "Các lần xem" are gone everywhere. Stories look and work exactly as before.
Spec, read first: `docs/modules/film.md` (Models, Use cases, Reads, How the owner uses it), `docs/modules/vault.md` → Phase 3 — `Work`, Reading runs, `docs/modules/fiction.md` → Models, Use cases. Every text word for word from there.
Approved by the owner (2026-12-27): the spec; deleting the columns (destructive migration); the content of the sync bundles that follows. No real data exists and no database has ever synced: no conversion of old files, bundles or backups; a bundle or conflict made before this change is not read. No new dependency.
Starts after `fix-2-money-privacy.md` is on `main`: what it changed in the importers (tag ids in `CheckedRow.references`, beside the film's source), in `preview_import` and in the "(NSFW)" labels stays, with its tests.

## Code
**vault**
- `models.py`: `progress` leaves `Work` and `WORK_FIELD_ORDER`; `WORK_PROGRESS_MAX_LENGTH` goes to `fiction/models.py` (`PROGRESS_MAX_LENGTH`). `Work.keeps_runs: ClassVar[bool] = False`. `RunStatus` labels "Đang đọc", "Đã đọc", "Bỏ dở"; `WorkRun` "lần đọc";
  `OPEN_RUN_HAS_END_MESSAGE` and `SECOND_OPEN_RUN_MESSAGE` from the spec's table.
- `services/works.py`: `WorkData`, `work_data`, `_work_values` and the text of `InvalidWorkValue` lose the progress. `services/runs.py`: `_is_work` becomes `_keeps_runs` (the model of the kind is a `Work` with `keeps_runs`); `NotAWork` becomes `NotAStory`; the two texts "lần đọc".
- Only one kind has runs now, so what let a module choose words goes: the `labels` arguments of `run_text` and `_run_body` (they read `RunStatus`), `runs_label`, `new_run_heading`, `run_status_labels`, `status_labels` and `_labels_for` in `admin_runs.py`. `run_lines`: "Lần đọc {n}". The API addresses stay.
- Migration: the new labels and texts, and the runs of films deleted (`entry__kind="film.film"`; made-up data of a try run would keep rows no page shows; their notes may stay in the search index until the film is written again, accepted).
  Reverse: `RunPython.noop`, deleted rows do not come back; historical models only.

**fiction**: `Fiction.progress` (same field, label and help) and `keeps_runs = True`; `progress` in `FICTION_FIELDS`, `create_fiction(progress="")`, cleaned (NFC, trimmed) and checked there with the new `InvalidFictionValue` text; API schemas keep `progress`.
  All three places that make a story pass it by name, for `work_data` ignores a key it does not know and would lose it without a word: `api.py`, `admin.py` (`save_model`) and `imports.py`. The admin form keeps its order (after "Trạng thái").
  `makemigrations` must find nothing to do for `fiction`: the column does not move.
**film**
- `models.py`: `Episode` loses `watched`, `watched_on` and `film_episode_date_only_if_watched`. One migration, `progress` removed too.
- `services.py`: `mark_watched_up_to` goes; `EPISODE_FIELDS = {"title"}`; the text of `InvalidEpisodeValue`: "Tên tập tối đa 200 ký tự.". `selectors.py`: `watched_count` goes; `SeasonSummary(season, episodes)`.
- `api.py`, `schemas.py`: no `watched-up-to`, no `watched*`, no `progress`; `FilmPatch`, `EpisodeRangeIn` and `EpisodePatch` get `extra="forbid"` as `FilmIn` and `RunPatch` have, so a key that is gone answers 422 instead of being ignored. `admin.py`: no run mixins; "Mùa 1: 12 tập". `chunk_sources.py`: no runs.
- `exports.py`: "Số tập" (`12`, "" for none) right after "Trạng thái"; "Tiến độ", "Các lần xem" and "Tập" go. `imports.py`: no "Tiến độ", no "Lần xem".
**portability**: `work_columns.py` keeps what both kinds share; "Tiến độ", "Lần đọc" and their checks (`_runs`, `_unreadable_run`) move to `fiction/imports.py`, columns in the same order and with the same texts as today. A film table or JSON file with one of them gets the existing "Cột “Tiến độ” không có trong mẫu Phim. …"; in a `.md` file it is kept in the review, as every unknown key.
**Names of spec parts** in docstrings and comments: "Reading and watching runs" → "Reading runs"; nothing may point to "Unknown watch date" (`shared/partial_date.py` too). Search for `watched`, `lần xem`, `đọc/xem` at the end: what stays is the label of `ProgressStatus`.
`backend/tests/test_architecture.py`: the allowed names (`WORK_PROGRESS_MAX_LENGTH` out; what `fiction/imports.py` newly needs from `portability` in).

## Tests first
- `vault/tests/test_works.py`, `film/tests/test_film.py`: `WorkData` has no `progress`; `update_film` refuses it (`InvalidWorkValue`); the API answers 422 for `progress` on create and on change, alone and beside a valid key, and writes nothing; the same for `watched` when episodes are added and when one is changed.
- `fiction/tests/test_fiction.py`: progress NFC and trimmed, 50 characters pass, 51 refused with the text; changing it stamps once, the same value writes nothing. A story made through the API, the admin's add page and an import keeps the progress it was given (one test each).
- `vault/tests/test_runs*.py`: the film half of parametrised tests goes, the story half stays whole; a rule that only a film's test covers today (open run, API errors, a trashed work's 404, the redirects of the run page, the JSON list in `test_import.py`) moves to a story with its assertions; so do the fixtures of `test_run_text.py` (date shapes, one query), `fiction/tests/test_fiction_export.py` and `portability/tests/test_export.py`; `add_run` on a film: `NotAStory` with its text, 400 through the API, nothing written; the new texts.
- `film/tests/test_episodes.py`, `test_film_api.py`: rename (200 characters, 201 refused); `watched` is an unknown key for the service; `watched-up-to` answers 404 or 405; the answers hold exactly the spec's fields.
- The privacy tests that wrote `progress` or `watched` (`test_film_visibility.py`, the 404 tests of `test_film_api.py`) use `review` and `title`: with a key that is gone they would stop at 422 or `InvalidWorkValue` and prove nothing. They keep checking that nothing changed, for hidden and trashed films, every write.
- `film/tests/test_film_admin.py`: no "Tiến độ", "Các lần xem", "đã xem" on the add and change pages; "Mùa 1: 12 tập"; "—" without episodes. `fiction/tests/test_fiction_admin.py`: the fields and their order as before.
- Export: the exact film columns; "Số tập" 12 and empty. Import: the template of films and of stories; "Tiến độ" or "Lần xem" in a film file (CSV, JSON and `.md`) as any unknown column; stories as before.
- `assistant/tests/test_entry_chunks.py`: "Lần đọc 1: …" for a story, none for a film.
- `backend/tests/test_migrations.py`: a film with progress, a watched episode and a run, a story with progress and a run, before the migrations: afterwards the film and its episode are there, its run is gone, the story, its progress and its run are untouched.
- Sync tests that used a watched mark or a film run (`test_round_trip`, `test_take_back*`, `test_pick_fields`, `laptop.py`) keep what they prove with episode titles, added episodes or a story's run; the test of an undated watched episode goes with its rule.
- Canary: factory, probes and `test_owner_text.py`, `test_outbox_complete.py` follow; the canary stays in the episode titles.

## Checks to run
The tests of `vault`, `fiction`, `film`, `portability` and `assistant`; in `backend/apps/sync/tests`: `test_round_trip.py`, `test_take_back.py`, `test_take_back_page.py`, `test_pick_fields.py`, `test_comparison.py`; in `backend/tests`: `test_architecture.py`,
`test_owner_text.py`, `test_migrations.py`, `test_outbox.py`, `test_outbox_complete.py`; the canary scan with `-k "film or fiction or run or episode"`; the light `check.py` steps.

## Done when
The spec's rules above each have a passing test, no test of a story or of a rule that stays is weakened or dropped, and the search finds no leftover. No existing migration is changed. A behaviour the spec leaves open: stop and report.
