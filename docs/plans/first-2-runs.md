# Plan: a story without reading runs

**Goal**: "Các lần đọc" and "Thêm một lần đọc" are gone everywhere. "Tiến độ" alone says where the owner is; everything else of a story looks and works as before. Starts after `first-1-last-visit.md` is on `main`.
Spec, read first: `docs/modules/fiction.md` (top part), `docs/modules/vault.md` → "Deleting a record that has no trash", `docs/modules/portability.md` → Columns, `docs/modules/location.md` → Rules → Last visit (the one partial date that stays).
Approved by the owner (2026-12-29): deleting the table with its rows (destructive migration) and the content of the sync bundles that follows. No real data exists: no conversion of old files, bundles or backups. No new dependency.

## Code
**vault**
- Gone: `admin_runs.py`, `services/runs.py`; in `models.py` `WorkRun`, `RunStatus`, `Work.keeps_runs`, `RUN_DATE_HELP`, the two run messages and the import of `PartialDateField`; in `selectors/works.py` everything about runs (`work_lines` stays); `internal.run_notes_of` and its use in the search document; `RunIn`, `RunPatch`, `RunOut`; the four routes and `runs_router`;
  the registration in `admin.py`; the exports in the `__init__.py` files.
- One migration that deletes the model. Reverse: Django's own (an empty table); deleted rows do not come back. Existing migrations stay as they are.
- What only runs used and nobody else needs goes too: `partial_date.last_day` with its tests, and whatever else a search shows. `shared/partial_date.py`, `PartialDateField` and its branch in `sync/comparison.py` stay for the place; the docstring names only `location.md`.

**fiction**: the run mixins, the "runs" field and `save_new_run` leave `admin/stories.py`; `keeps_runs` leaves the model; `exports.py` loses "Các lần đọc"; `imports.py` loses "Lần đọc", `_runs` and `_RUN_ARROW_RE`; `chunk_sources.py` loses the run lines.
  A file with the column "Lần đọc" gets the existing answer for an unknown column; in a `.md` file it is kept in the review, as every unknown key.
**config**: `runs_router` leaves `api.py`.
**What must not change**: saving a story goes where Django sends it; the NSFW box stays in the story's first fieldset (it was placed around the run fieldset: check both pages); stages, chapters and AI summaries; `Work` of films.
Search at the end for `WorkRun`, `workrun`, `RunStatus`, `keeps_runs`, `run_text`, `Lần đọc`, `lần đọc`: what stays is old migrations with their tests, and "Lần đọc gần nhất" of the mail box in `finance`.

## Tests first
- `fiction/tests/test_fiction_admin.py`: neither text on the add and the change page; a posted `new_run_status` changes nothing; the NSFW box in the first fieldset; saving returns to the list, "Lưu và tiếp tục" to the page.
- API: the two old addresses answer 404, with and without the PIN. `/admin/vault/workrun/` answers 404.
- Export: the exact story columns. Import: the exact template of stories; "Lần đọc" in a CSV and in a `.md` file as any unknown column. `assistant/tests/test_entry_chunks.py`: a story's lines hold no reading.
- `backend/tests/test_migrations.py`: a story with progress, a chapter with a note and a run before the migration: afterwards the story, its progress and the chapter are untouched and the table is gone. The older test of `0024_story_runs_only` reads the old state only through historical models and keeps what it proves.
- Tests whose subject is something else keep what they prove with another record of the same shape (a child list: names, tags, a person's relationships; a page without bulk deletion: categories; a token of a sibling: follow decisions): `laptop.py`, `test_pick_fields`, `test_round_trip`, `test_take_back`, `test_comparison`, `test_stale_delete`, `test_chapters`, `test_export`.
  One goes only when the same proof is already there without a run; the answer names each test that goes and the one that proves the same.
- `vault/tests/test_runs*.py`, `test_run_text.py` go with the feature. Canary factory, probes and admin scan, `test_architecture.py`, `test_owner_text.py`, `test_outbox_complete.py` follow.

## Checks to run
The tests of `vault`, `fiction`, `film`, `portability` and `shared`; `assistant/tests/test_entry_chunks.py`; the sync test files named above; in `backend/tests`: `test_architecture.py`, `test_owner_text.py`, `test_migrations.py`, `test_outbox.py`, `test_outbox_complete.py`; the canary scan with `-k "fiction or story or entries"`; the light `check.py` steps.

## Done when
The search finds no leftover, no rule that stays lost its test, and the pages of a story show everything else as before. No existing migration is changed. A behaviour the spec leaves open: stop and report.
