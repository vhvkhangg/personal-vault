# One status line for sync and backup (S10)

**Goal.** One sentence with the next step and its button, on the admin home page and on Máy này, and the small gaps beside it.

**Read:** `docs/modules/sync.md` → "One status line (S10)" (the rows, texts and rules: this plan does not repeat them), "Pages without the PIN", "Nothing left to guess (S8c)" ("“Đồng bộ ngay” answers"); `.claude/rules/*.md`.
Code: `sync/selectors.py` (`machine_status`, `_problems`, `_folder_status`, `_open_conflicts_seen`), `sync/admin.py` (`changelist_view`, `sync_now_view`), `sync/services/backup.py`, `services/start.py`, `services/secrets.py`,
`services/push.py` (`_OWN_PROBLEMS`), `sync/models.py` (`BackupProblem`, `ProblemKind`, `ASKABLE`), `config/startup.py`, `portability/templates/admin/index.html`, `portability/templatetags/portability.py` (the pattern of a tag).

## Change
- **`sync/status_line.py`** (new; beside `old_versions` in the layers of `pyproject.toml`, above `services`, added to `test_selectors_take_the_privacy_mode` as `old_versions` is): `LineKind` (TODO, WAIT, FINE), `LineAction` (an enum, no address or label:
  TURN_ON, CHOOSE_FOLDER, SYNC, SYNC_PAGE, CONFLICTS, PIN), `StatusLine(kind, text, action | None)` and
  `status_line(*, mode, now, folder_state: FolderState | None = None)`. The 17 rows in the order of the spec, one plain function per question, the first that holds wins; the later ones are not computed (the conflicts are the costly one). `folder_state` is what the caller just
  read of the folder; without it only `adapters.chosen_base_dir()` is asked (an `OSError` there is row 7), never the folder itself. Names, times and flags only.
  What it shares with `machine_status` (the open requests, the conflicts seen) is one function each in `selectors.py`, used by both. Row 13 asks `services.has_to_send()` (new, `services/push.py`): an unsent change, an `OutgoingBundle`, or anything `recovery_push` would send
  (asks, `gives_up`, send-backs). Row 15: the request is open and its `asked_in` is set and `recovery_push` does not send it again; before that it is row 13.
  Every `ProblemKind` and `BackupProblem` belongs to a row: an exhaustive mapping, no `else` that swallows a new one. Of several problems in one row, the first machine by name. `NOT_SET_UP` kept by an older version counts as row 6.
- **`sync/templatetags/sync_line.py`** (new; a layer beside `admin`): `{% sync_line %}` (inclusion tag, takes the context for the mode; arguments `folder_state=None`, `on_sync_page=False`) with **`templates/sync/_status_line.html`**: addresses and labels, Django's own message styles
  (`messagelist`: warning, info, success), `role="status"`. SYNC is a POST form with the CSRF token to `admin:sync_sync_now`; the others are links. PIN: `privacy-unlock` with `next` = the open conflicts. On Máy này TURN_ON and SYNC_PAGE show no button.
- **`portability/templates/admin/index.html`**: the line above `{{ block.super }}`. **`machine_change_list.html`**: the line first (with `sync_status.folder_state`), the sentence about Google Drive under it when sync is on, then `<h2>Chi tiết</h2>` and what the page shows today.
- **`sync_now_view`**: after the sync, also after a `SyncError`, `services.backup_if_due(now=…)` with `BackupError` suppressed (it keeps its own problem), before the status is read. The docstring of the command `sync_now` says that it does the sync only.
- **`services/backup.py`**: `backup_if_due` is due also when `machine.backup_problem` is set. `_seal_copy`: `ignore_cleanup_errors=True`. A failure to list or remove old backups after a good one is logged as a warning and keeps no problem (the label of `FOLDER` loses "hoặc dọn"). `_clear_staging` logs the type of the error as a warning and goes on; `start.py` uses this one instead of its own copy.
  `BackupProblem.KEYS` with the text of `KeysNotFound` (one constant); `_backup_keys` keeps it for `KeysNotFound`, `NOT_SET_UP` stays for no machine. `push.py`: `KeysNotFound` → `ProblemKind.OWN_PASSPHRASE`. A migration for the choices only (`0022`).
- **A full disk**: `adapters.is_disk_nearly_full()` (`shutil.disk_usage` of `DATA_DIR`, under 1 GiB; an `OSError` means no) and one function in `backup.py` that gives the `BackupError` of a message, or of `DISK_FULL_MESSAGE` when the disk is nearly full. Used wherever
  `LOCKED_MESSAGE` and `_NOT_REPLACED_MESSAGE` are raised, `start.py` included. `config/startup.migrate_data`: on a database that is not damaged, a nearly full disk ends the process with that text (as `take_over_data` does with an error), else the error surfaces as today.
  `backend/conftest.py`: every test gets a disk with room, whatever the computer has.

## Tests first (one line per rule)
1. Each of the 17 rows alone, exact text, kind and action, with and without the PIN; row 17 with no other machine, with two (the latest), and the three ways to write a time around local midnight. Row 13 by each cause: a change, a bundle that waits because the folder failed after it was recorded (the folder problem gone), a request just made, the other machine's request, a send-back.
2. The order: for each neighbouring pair of rows that can hold together, the upper one shows (parametrised; row 11 without the PIN only). Among them: an unopened identity file leaves a missing key for sync and a folder problem for the backup → row 6; the request sent → row 15.
3. Every `ProblemKind` × (this machine, another) and every `BackupProblem` gives a line that is not row 17.
4. Without the PIN: an open NSFW conflict is row 11 and nothing else of it; a normal and a hidden one is row 10; no text holds a digit but in row 17's times, the two fixed numbers (1 GB, 15 minutes) and a machine's name.
5. Home: the line and its button for an owner, not for a visitor; reading the folder or a key file fails the test; `sync-folder.txt` unreadable → row 7 and the page still opens.
6. Máy này: a folder gone since the last sync → row 7 at once; no button that only opens this page; "Chi tiết" and today's lines still there; before turning on, the line and the form.
7. The links: each answers 200 for the owner; "Mở NSFW" ends on the open conflicts after the right PIN.
8. "Đồng bộ ngay": makes the backup of the day with nothing to send; one press after the folder came back clears both problems and gives row 17; a failed sync still tries the backup; a failed backup gives the warning of S8c, no error page.
9. `backup_if_due`: done today with a problem kept → again; done today without one → not; an old backup that cannot be removed → no problem, and not due.
10. Set up and no key anywhere: the backup's text and kept problem, sync's kept problem, row 6; keys back and one press → row 17. No machine: still "bấm “Bật đồng bộ”".
11. A file in the temporary folder held open (as in `test_start_check.py`): the backup succeeds, no problem kept; an old folder held: a backup and a restore go on, and a later backup removes it.
12. Nearly full: each place of `LOCKED_MESSAGE` and `_NOT_REPLACED_MESSAGE`, the exit code 1 and text of `start_check`; `migrate_data` with a whole database (text, no traceback) and with a damaged one (still the restore page); with room, all as before.
13. The canary's `index` and Máy này pages with an open NSFW conflict.

Tests that say otherwise today follow the spec: `test_backup.py` (`not_set_up` with a machine and no key), `test_sync_now.py` (a warning for a backup problem that the same press puts right), the label of the folder problem.

**Checks:** pytest `-n auto -q` on `backend/apps/sync backend/apps/media backend/apps/portability backend/apps/users backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_migrations.py`, the canary with `-k "index or sync or admin"`, then the
static steps of `scripts/check.py`.
**Approved:** the design with its texts (owner, 2026-12-25). No dependency, no change of the sync format or of a privacy rule; the migration changes no row.
**Real situations behind the parts:** Google Drive not started yet, a laptop closed with changes on it, both machines editing one story, a disk that fills up, an antivirus reading a new file (all ordinary); a machine that lost its keys (rare, but its text led nowhere).
**Done when** the tests pass, both pages show the line, and no text names a button that the page it sends to does not have.
