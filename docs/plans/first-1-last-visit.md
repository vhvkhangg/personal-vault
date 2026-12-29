# Plan: a place keeps its latest visit

**Goal**: one new box "Ghé gần nhất" on a place, a date as exact as the owner remembers, typed over at the next visit. No history, no note of its own.
Spec, read first: `docs/modules/location.md` → How the owner uses it (walk-through 9), Admin texts and layout, Rules → Last visit, Models, Use cases, API, Export; `docs/modules/assistant.md` → the line "place:". Every text word for word from there.
Read also `backend/shared/partial_date.py` (parse, show, first_day) and `check_run`'s date part in `vault/services/runs.py` (how "not after today" is decided in Vietnam time).
Approved by the owner (2026-12-29): the field, its column (a migration that only adds), and that it travels in the sync bundles. No new dependency.

## Code (`backend/apps/location/`)
- `models.py`: `Place.last_visited_on = PartialDateField("ghé gần nhất", help_text=…)`. One migration, `AddField` only.
- `services.py`: `last_visited_on` in `PLACE_FIELDS`, after `status`. `clean_place_fields` gets a keyword `now` and cleans it: not a text, unreadable, before 1900 or after today → `InvalidVisitDate` (`field = "last_visited_on"`, the message is `partial_date.INVALID_DATE_MESSAGE`).
  A cleaned date that is not empty and differs from the current one sets `status` to Đã đến in the result, whatever status was sent. All callers pass `now` (the form: `vault.clock.now()`).
- `schemas.py`: `last_visited_on: str = ""` in `PlacePatch` (so `PlaceIn` too), `str` in `PlaceOut`, as stored.
- `admin.py`: the box after "Trạng thái" on the add and the edit page, a plain text box (`autocomplete="off"`) that shows the date as the owner types it (`partial_date.show`), and the list column "Ghé gần nhất" after "Trạng thái", "—" when empty.
  Opening and saving a place without touching the box changes nothing (no write, no new rev): a stored `2026-12` shown as `12/2026` is the same date.
- `exports.py`: column "Ghé gần nhất" after "Trạng thái", as shown. `chunk_sources.py`: ("Ghé gần nhất", the shown date) after "Trạng thái".
- `shared/partial_date.py`: the docstring points to `docs/modules/location.md` → Rules → Last visit as well as to the runs. Nothing else changes there. `sync/comparison.py` already shows such a field; change nothing in `sync`.

## Tests first
- `test_places.py`: `20/12/2026`, `12/2026`, `2026`, `2026-12-20` and "" are stored as the spec says; refused with the text: `31/02/2026`, `1899`, tomorrow, next month, next year, `hôm qua`, a number, None. Accepted: today, this month, this year, with a frozen clock at 23:30 UTC (already the next day in Vietnam).
  Status: none or Muốn đến with a new date → Đã đến, on create and update; Muốn đến sent in the same change → Đã đến; the same date again with Muốn đến → stays Muốn đến; emptied date → the status stays; Đã đến without a date is fine. The same date typed another way writes nothing (rev and outbox unchanged).
- `test_http.py`: create, patch, clear, read (`2026-12`); 400 with the text and nothing written.
- `test_admin.py`: walk-through 9 whole; the box, its help and place in the form; the list column with a date and "—"; a refused date keeps what was typed and marks this field; save without a change writes nothing.
- The export's exact columns; `assistant/tests/test_entry_chunks.py`: the line of a place with and without a date.
- Sync, in `backend/apps/sync/tests`: `test_round_trip.py`: the date arrives as it is; a bundle whose place holds `05/2019` (not the stored form) is refused as the test for a run's date does; `test_comparison.py`: shown as `05/2019`, and an unreadable stored value as the run test there expects;
  `test_pick_fields.py`: both machines changed it: one choice, both dates readable; `test_take_back.py`: an old version brings the old date back.
- `backend/tests`: `test_owner_text.py`; the canary factory gives its place a date; `test_migrations.py` only if a test there names the place's columns.

## Checks to run
The tests of `location`; `assistant/tests/test_entry_chunks.py`; `shared/tests/test_partial_date.py`; the four sync files above; `test_owner_text.py`, `test_architecture.py`, `test_outbox_complete.py`, `test_migrations.py`; the canary scan with `-k "place"`; the light `check.py` steps.

## Done when
Every rule and text of the spec part has a passing test and no existing test is weakened. No existing migration is changed. A behaviour the spec leaves open: stop and report.
