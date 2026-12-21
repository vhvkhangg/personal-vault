# Plan pre9-1: a faster gate that checks more

**Goal.** The full gate takes about 35 minutes, mostly the canary scan: each of its ~950
tests builds the whole synthetic vault again (~10 s on this machine). Build it once per
test process, keep every probe, session state, assertion and self-test, and close three
gaps in what the tests see. No product code changes; if a test change shows a real leak,
stop and report it.

Read: `docs/privacy.md` → How it is tested, `backend/tests/canary/` (`test_canary.py`,
`scan.py`, `factory.py`), `backend/apps/media/tests/factories.py` → `configure_drive`.

## 1. One synthetic vault per process (`test_canary.py`)
- A module-scoped fixture `baseline` opens an outer `transaction.atomic()` on the test
  database (pytest-django: `django_db_setup`, `django_db_blocker.unblock()`), configures
  the synthetic drive in a `tmp_path_factory` folder, runs `build_fixtures()` and yields
  the `Fixtures` with that folder. At the end it **always rolls back**, also when a test
  failed, so no other test file in the same process ever sees these rows.
- The existing function fixture `fixtures` keeps its name and its assistant handling. It
  hands each test its own world on top of the baseline:
  - database: pytest-django's per-test transaction, now a savepoint inside the outer one;
  - its own deep copy of the `Fixtures` object (ids, names, `probe_ids`, the fake fetcher);
  - its own copy of the drive folder with `settings.SYNC_DIR` on it, and the fake keys and
    cipher of `configure_drive`. Split that helper if needed so that the per-test part
    writes no database row; its other callers keep working unchanged;
  - process-level caches that outlive a test (`apps.media.services._identities`,
    `_retry_key_after`, `answers._jobs`) as they were at the baseline.
- Keep everything out of the module scope that a test may change.
- A clock that moved on between baseline and test must not matter. If a check depends on
  it, build that part per test rather than loosening the check.

Tests first (new, in `test_canary.py`):
- a test that deletes PRIVATE rows, adds an image file, edits the `Fixtures` object and
  fills the caches, then a second one that finds the baseline untouched; make the pair
  independent of order (each checks the start state, then makes the mess).
- after the baseline is torn down, the database holds no entry (call the fixture's
  underlying context manager directly in a test).

## 2. The differential check really removes every PRIVATE fixture (`factory.py`)
- `delete_private()` leaves the owner-added platform that only PRIVATE accounts use
  (`_accounts`, `secret_platform`). Delete it after the accounts.
- Test first: after `delete_private()`, no row of any installed model has a primary key in
  `private_ids` or `secret_ids`, and no text or JSON column of any model contains `CANARY`
  or its normalised form. Walk `django.apps.apps.get_models()`; no hand-written list. An
  exception (for example the sync log, which keeps ids of deleted records) needs a one-line
  reason in the test. If something else is left, delete it in `delete_private()` too.

## 3. Every session state asks for a real PRIVATE row (`scan.py`)
- The four sampled states use `sample_ids()`, which has no Reader page, platform or other
  model that no entry owns: those probes only ever ask for ids they cannot find. For a
  probe with `targets`, add the first PRIVATE id of each target model to the sampled ids.
- Work out `sample_ids()` and the ids per target once per baseline (the `probe_ids` cache
  on `Fixtures` is the place), and skip them for a probe that takes no id.
- Test first: for every probe with `targets`, the sampled ids hold a PRIVATE id of every
  target model that has a PRIVATE fixture; the two Reader page probes are named explicitly.

## 4. Architecture checks follow packages (`backend/tests/test_architecture.py`)
- `docs/adding-a-module.md` lets a long file become a package, but
  `test_http_layer_reads_only_through_selectors` and
  `test_api_routes_are_never_hidden_from_the_schema` read only `api.py` and `schemas.py`.
  One helper, `layer_files(name)`, returns `<app>/<name>.py` and every `<app>/<name>/**/*.py`;
  use it there and in `selector_files()`.
- Test first: the helper on a small folder tree in `tmp_path` finds both spellings and
  leaves out `tests/` and other files.
- `selector_functions_missing_mode` must also see `async def`. Test first.

## 5. `check.py --fast` without the canary scan (`scripts/check.py`)
- `--fast` skips `backend/tests/canary/test_canary.py`; docstring, `--help` text and the
  final line say so ("fast: no canary scan, coverage or audit").

## Must stay the same
The set of probes, the ids and names per probe in the PUBLIC state, the five states, the
assertions, the deliberately leaky self-tests. No test removed, skipped or loosened; no
new dependency; no product file touched.

## Checks to run
`test_canary.py` in parts (`-n 4`, with `-k`; the answer and meaning probes need a local
socket and cannot run in your sandbox: list them), `test_architecture.py`, the media,
location and outbox tests that use `configure_drive`, then `check.py --only format`,
`lint`, `types`. Report the time of
`-n 4 -k "test_public_mode_never_shows_private_data and fiction"` before and after.

## Done when
All of the above passes, and the report says how the isolation works and what, if
anything, had to be built per test.
