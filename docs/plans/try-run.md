# Trying the real app on data of its own

**Goal.** An agent can start the real app (launcher, prod settings, automatic sync, restore page) without any chance of
reaching the owner's data, sync folder, Google Drive or key. Owner approved 2026-12-24 (`AGENTS.md` hard rule 3).

**Read first.** `docs/modules/sync.md` → Finding Google Drive, Restore from the app (S8); `docs/architecture.md` → Settings.

## What to build
One switch: the environment variable `PV_TRY=1`, set only by `scripts/try.cmd`. Nothing else may choose a part of it, so data,
folder and key can never be mixed.

1. **`backend/config/env.py`** (standard library only, as now)
   - `is_try_run() -> bool`: true only when `os.environ` holds `PV_TRY` = `1`. Never read from `.env`: a line left there would
     move the owner's app to an empty vault.
   - `prod_data_dir()`: in a try run `<LOCALAPPDATA>\PersonalVault-try`, whatever `PV_DATA_DIR` says (the environment and `.env`).
   - `prod_key_service() -> str`: `PersonalVault`, in a try run `PersonalVault-try`.
   - `stand_in_drive() -> Path | None`: None, in a try run `<LOCALAPPDATA>\PersonalVault-try-drive`.
2. **Settings**: `base.py` gets `STAND_IN_DRIVE: Path | None = None` with a one-line comment; `prod.py` takes `SYNC_KEY_SERVICE` and
   `STAND_IN_DRIVE` from `env`. `prod_restore.py` inherits both.
3. **`WindowsDriveFinder.candidates`** (`backend/apps/sync/adapters.py`): with `settings.STAND_IN_DRIVE` set, return
   `drive_candidates([], <it>)` before looking at any real drive or the home folder.
4. **`scripts/start.cmd`**: `if not defined PV_PORT set "PV_PORT=8765"` instead of the fixed line. No other change.
5. **`scripts/try.cmd`** (new; CRLF or LF as `start.cmd`): `setlocal`; `PV_TRY=1`; `PV_PORT=8766`, so a real app that runs beside it is
   never answered by the wrong server; make `%LOCALAPPDATA%\PersonalVault-try-drive\My Drive` when missing. When the **folder**
   `%LOCALAPPDATA%\PersonalVault-try` is missing (not when only the database is: that is a case to try), and only then, first
   `manage.py migrate` and `manage.py createsuperuser --noinput` with the prod settings and `PYTHONPATH` as in `start.cmd`; account
   `try`, a password of 12+ characters written in the script, with a `rem` that both are for this throwaway vault only. A step that
   fails stops with its message and exit code 1. Then `call "%~dp0start.cmd"` and exit with its code.
   A `rem` at the top: what it is for, and that deleting the two folders starts over.

## Tests first
- `backend/tests/test_settings.py`:
  - in a try run prod uses the try folder, key entry and stand-in drive, also with `PV_DATA_DIR` set in the environment and in
    `_DOTENV`; the restore settings the same;
  - `PV_TRY` in `_DOTENV` alone, or with another value than `1`, changes nothing; without it prod has key entry `PersonalVault`
    and no stand-in drive.
  Set `LOCALAPPDATA` to a temporary folder in these tests; never touch the real one.
- `backend/apps/sync/tests/test_drive_finder.py`: with a stand-in drive the finder proposes its `My Drive\PersonalVault` and never asks
  for the computer's drives (`os.listdrives` replaced by one that fails the test) nor the home folder.
- `backend/apps/sync/tests/test_start_check.py`, beside the tests of `start.cmd`: the port is only set when none is given; `try.cmd`
  sets `PV_TRY` and its port before anything runs, makes the account only under the check of the folder, and calls `start.cmd`.

Run: `backend/tests/test_settings.py`, `backend/apps/sync/tests` (`-n 4`), then lint, format, types, imports, django.

**Ask-first**: none open. **Done when** the tests pass. Do not run `try.cmd` or `start.cmd`: Claude tries them after the review.
