# S8b — The restore page

**Goal.** The owner restores with buttons: from the app, or when the app finds no usable database at the start. No command to type. After S8a. Checked against the code by Codex (2026-12-23).

**Read first.** `docs/modules/sync.md` → Restore from the app (S8), Restore without the old database, Turning on from the page (S5b).

## Pieces
1. **One restore in a worker thread**, `apps/sync/services/restore_job.py` (Pattern: State). It calls `restore_backup` / `restore_backup_giving_up`; their `confirm` callback waits for the page's answer. `CHOOSING → PREPARING → ASKING (RestoreChoice) → INSTALLING → DONE`, and `FAILED` (message, and the missing numbers for `MissingOwnBundles`), from which the page starts again; `LEAVING` ends everything.
   - Every job has an id. An answer names it; one for another job or state changes nothing and shows the present state.
   - No answer for 30 minutes counts as "no" (the clean-up of temporary copies takes them after an hour).
   - An unexpected error becomes `FAILED` with a fixed text, logged by its type only. The page's own threads never touch the ORM.
2. **The restore server.** `config/restore_urls.py`; `config/wsgi_restore.py` (takes the lock of S8a, then `finish_cut_off_restore()`); `config/settings/restore_page.py` holds only the differences (`ROOT_URLCONF`, `SYNC_AUTOMATIC = False`, `APPEND_SLASH = False`, middleware: security, common, CSRF, X-Frame-Options), laid over prod by `config/settings/prod_restore.py`, and over the child settings in tests. Keep the names `wsgi_restore` and `prod_restore`: the guard hook, which keeps agents off the real data, knows them by how they begin.
   - `/khoi-phuc/` (GET, `no-store`) and its POSTs: start, answer, leave. `/` and `/admin/` lead there, so the usual address and bookmark work. Any other path: 404.
   - One standalone template with its own small style: no admin template, static file, session or messages framework. PREPARING and INSTALLING refresh by a meta tag.
3. **Ending a process**, `apps/sync/services/leave.py`: takes `changing_folder()` (busy → `SyncBusy` to the caller at once), then a daemon thread waits 1 s, so that the answer reaches the browser, and calls `os._exit(code)` still holding it. The exit sits behind an adapter; tests never end. One enum: `OPEN_RESTORE = 10`, `OPEN_APP = 11`, `ALREADY_RUNNING = 12`.
   - App: "Khôi phục từ bản sao lưu" on the sync page → a confirm page (text in the spec) → POST → `OPEN_RESTORE`.
   - Restore page: after `DONE`, and on leaving without restoring → `OPEN_APP`. During `ASKING` it first answers "no" and waits for the worker to end. Refused while `PREPARING` or `INSTALLING`.
   - Both answer with a waiting page: its script asks an address only the other server has (`/khoi-phuc/`, `/admin/login/`) every second and goes there once it answers 200; without a script it shows a link.
4. **`manage.py start_check`** (`requires_system_checks = ()`; never opens the live file through Django; ends with `SystemExit(code)`): first `finish_cut_off_restore()` and the sweep of old temporary copies (a computer without a machine never makes a backup, so nothing else would remove one), then the table in the spec. 0 start the app, `OPEN_RESTORE`, `ALREADY_RUNNING`, 1 with a message. Whole or damaged: `offline_database()` and SQLite's `quick_check`; a file without any table counts as no database. The search for backups gets typed outcomes for "none found" and "a folder that cannot be read" instead of comparing messages.
5. **`scripts/start.cmd`**: check → (restore server) → serve. After serve, 10 → restore server; after the restore server, 11 → serve; 12 anywhere → only open the browser; anything else → `:error`. The settings module is set again before each step. The browser is opened once per window.
6. **Migrating moves into `config/wsgi.py`**, where the lock is held (`SYNC_AUTOMATIC` only): lock → `finish_cut_off_restore()` → `migrate --no-input` → timer → serve. A separate migrate step before the lock could make an empty database while a restore swaps the files, or before a cut-off one is put right.

## Tests first
- Job: each transition; "no" leaves the live file byte-identical; a second start while one runs is refused; an answer with an old id; no answer in time; leaving during `ASKING`; an error in the thread: `FAILED`, its text not in the log; missing own bundles → numbers → giving up works.
- Page (test client, restore URLs and settings): choose → prepare → notes → yes → restored; "no"; `/`, `/admin/`, another path; POST without a CSRF token 403; a foreign `Host` 400; `no-store`; works with the live file deleted, garbage and whole; no text contains `--`.
- `start_check`: a restore cut off after each step, then the check: the old database is back before anything could make a new one; each row of the spec's table; a whole database without a machine starts the app even when backups exist.
- The app's start in a real process: a new data dir gets its tables; an older database is migrated; while another process holds the lock no file is made or changed; a cut-off restore is put right first.
- Left from S8a (`test_restore_cut_off.py`): the first move of a swap refused (another program holds the database) → every file as before and no marker.
- App button: login and POST needed; busy → the reason, nothing ends; the code given to the adapter; the new address in the canary scan's list of admin pages.
- Real processes (extend `test_restore_process.py`, its child settings and null key store): the restore server on a free port, a restore over HTTP, exit code 11, the restored database opens.
- `start.cmd` is read, never run: a test checks that its codes are those of the enum.

Run the tests of `sync` and `backend/tests`, then lint, format, types, imports, messages.

**Ask-first**: none (no dependency, format, migration or privacy rule changes; the page without a login is part of the approved design). **Done when** the tests pass. **Never** run with the real settings or data dir, and never run `start.cmd`.
