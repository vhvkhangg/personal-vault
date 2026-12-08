# Plan 5.6 — Backups and restore

Spec: [modules/sync.md → Slice 6](../modules/sync.md). Owner approved 2026-12-08.
Design summary: [sync-backup.md → Backup and restore](../sync-backup.md).

## Goal
A daily sealed copy of the database per machine in `PV-Backup\`, pruned to 14 days with
a backup + 12 months; a restore command; after a restore, the next sync catches up from
this machine's own bundles. Usable in admin ("Sao lưu ngay", status) and by command.

## Approved ask-first items
- Migration adding fields to `sync.Machine` (additive, reversible; no data migration).
- The app deletes this machine's own old files in `PV-Backup` (pruning). Nothing else is
  ever deleted; `PV-Sync` stays append-only.
- No new dependency: `sqlite3`, `gzip`, `hashlib`, `socket` from the standard library.

## Files and functions
- `apps/sync/models.py`: `Machine` + `last_backup_at`, `last_backup_name`,
  `backup_problem` (`BackupProblem` TextChoices: `not_set_up`, `folder`, `damaged_copy`,
  `check_failed`, `unexpected`), `backup_problem_at`. Migration `000N_backup_fields`.
- `apps/sync/adapters.py`:
  - `BackupFolder(path)` like `SyncFolder` (names, read, `write_new`) plus
    `delete(name)` that refuses any name not matching this machine's backup pattern;
    `backup_folder()` → `SYNC_DIR / "PV-Backup"` or None.
  - `DatabaseCopy` Protocol + `SqliteCopy`: `copy_to(path)` (`VACUUM INTO`, a bound
    parameter, on the default connection) and `is_intact(path)` (`PRAGMA
    integrity_check` through `sqlite3` on that file). Tests may use the real one: it
    works on the test database.
- `apps/sync/backups.py` (pure, no Django): backup file name make/parse
  (`<machine>-<YYYYMMDD>-<HHMMSS>.bak.age`, local time from `settings.TIME_ZONE`) and
  `to_delete(names, *, machine) -> list[str]` (the retention rule; newest always kept;
  other machines ignored).
- `apps/sync/services/backup.py`: `backup_now(*, now) -> str` (file name),
  `backup_if_due(*, now) -> str | None`, `restore_backup(name, *, now)` and
  `list_backups() -> list[BackupFile]` for the command; domain errors with fixed
  Vietnamese messages. One lock per process (like `sync_now`). The temporary copy lives
  in `settings.DATA_DIR` and is always deleted (`finally`).
- Restore details: app running = a TCP connect to `127.0.0.1:settings.APP_PORT`
  succeeds (add `APP_PORT = 8765` to `config/settings/base.py`; `start.cmd` keeps its
  own copy, with a comment pointing to it). Read this machine's name, then
  `connection.close()` before moving files. Schema check: every `(app, name)` in the
  backup's `django_migrations` for our apps must exist on disk
  (`MigrationLoader(None).disk_migrations`), else "newer app". Clear `django_session`
  in the restored file with `sqlite3` before renaming it into place.
- `apps/sync/services/transfer.py`: `_receive_own_newer(session, now=...)` (own bundle
  files above `max(Machine.sequence, highest own ReceivedBundle)`, same checks and gap
  rule as `_pull_machine`, which may take a start number), called in `_sync_now`
  **before** `_push`.
- `apps/sync/services/apply.py`: `_waiting_by_machine` yields this machine's name first;
  `retry_held` also retries open `both_edited` conflicts whose `machine` is this
  machine's name, looping until a pass applies nothing; such a conflict closes as
  "applied".
- `apps/sync/timer.py`: each tick calls `backup_if_due` after `sync_now`, in its own
  try (a failed sync does not stop the backup; a failure is kept on `Machine`).
- Admin: status (last backup time and file, problem text) and a "Sao lưu ngay" POST
  button on the machine page, PRIVATE only, through the services and a selector.
- Commands `backup_now`, `restore_backup [--list] [name] [--yes]`; `scripts\restore.cmd`
  (prod settings, like `start.cmd`, runs `restore_backup %*`); README section "Restore a
  backup" (the owner's rehearsal: list, restore yesterday's copy, start, check, and how
  to go back to the moved-aside files).

## Tests to write first
1. Name make/parse round trip; foreign and malformed names ignored.
2. `to_delete`: 14 days with backups over gaps of weeks; several per day keep the
   newest; 12 months; the newest always kept; another machine's names never listed.
3. `backup_now`: file appears; opens back (passphrase, gunzip) to a database with the
   same rows; temporary copy gone; `Machine` updated; pruning ran.
4. A copy failing the integrity check (fake `DatabaseCopy`): no file, problem kept.
5. Not set up / no folder: fixed message, no file.
6. `backup_if_due`: once per local day; a second `backup_now` the same day allowed.
7. Timer: backup runs after a failed sync; a failed backup keeps a problem, never raises.
8. Restore round trip into a temporary data dir: old files moved aside (not deleted),
   rows equal the backup, sessions gone.
9. Restore refusals, each leaving every file as it was: app port answering, another
   machine's file, wrong passphrase, damaged file, newer migrations.
10. Catching up (two machines, slice 3 style): bundles 1..5, backup after 2, restore,
    sync → state equals before the restore; an own change on top of the other
    machine's later bundle applies after it; unsent changes are pushed again; a
    crash-leftover own file is skipped; own bundles received once; the push in the same
    sync does not hide them.
11. Admin button and status: PRIVATE works, PUBLIC refused; canary green.

## Risks
- `VACUUM INTO` through Django's connection while the timer thread writes: it takes a
  read snapshot (WAL); verify in test 3 under a concurrent write if cheap (estimate).
- Windows file locks: moving an open database fails; that is the intended stop.
- Retry loop in `retry_held` must terminate (a pass with no progress ends it).

## Done when
Tests 1–11 pass, `uv run python scripts/check.py` is green, the migration checklist is
done, `docs/PROGRESS.md` says "review (Claude)", everything is committed and pushed.

## Review
Round 1 of `3d7ddd4` (gate green, 321 s). The spec's "Catching up after a restore" and
"Restore" were corrected (`docs/modules/sync.md` → Slice 6); build to the new text.

1. **important** — `services/transfer.py:337-341`: the restored database's unsent changes
   are pushed again. They were already in own bundle `Machine.sequence + 1`; if the other
   machine edited the record since, the resent (old base, old rev) item is a false
   BOTH_EDITED conflict there, and "Lấy bản máy kia" would bring back stale data. Fix:
   receiving that first own bundle marks the restored unsent changes as sent. Test: two
   machines, an unsent record at backup time, the peer edits it after bundle 3, restore,
   sync both ways → no conflict on either machine.
   Fixed in `79db14e`. A receipt marks the revisions it covers, including a coalesced
   prefix proved during replay. Edits made after the sender captured its outbox stay pending.
2. **important** — `services/apply.py:156-188` with `records.py:60-78`: an item carries
   the first unsent base and the last rev. Backup between two edits of one record before
   a push (r0→r1 unsent, then r1→r1') → own item (base r0, rev r1') vs here r1 → a
   conflict nothing can ever close. Fix: an own change applies when its base is here or
   this machine's outbox holds a chain of its own changes from that base to the rev here.
   Test: that exact sequence → no open conflict, record at r1'.
   Fixed in `79db14e`.
3. **important** — `services/transfer.py:341` (`complete=False` skips every apply) and
   `services/apply.py:376-380, 442-444` (`_ReplayWaiting` rolls back a peer bundle and
   `break`s with no problem recorded): the other machine's bundles, and their hides,
   stop applying, silently. That breaks "a hide applies at once" (`docs/privacy.md` →
   Sync). Fix: catching up never blocks the other machine's bundles; a held change
   whose base now matches the rev here applies by itself (closes as "applied"), retried
   until a pass applies nothing; any bundle that still has to wait records a
   `SyncProblem` with a fixed text. Remove the replay machinery this makes unnecessary
   (`_ReplayWaiting`, the apply gate, `_keep_replay_hidden`, and `_decide_replay` if no
   test needs it). Tests: a peer bundle behind an own held change → its hides apply and
   the problem is shown; a peer edit based on an own bundle not yet replayed applies
   once the own bundle does.
   Fixed in `79db14e`. A waiting bundle reports a problem and retains its verified
   hides by UUID even if Drive temporarily withholds the file.
4. **important** — `services/backup.py:253-281`, `transfer.py:337`: after a restore,
   records hidden after the backup show in PUBLIC mode until the first sync finishes
   (the test at `tests/test_restore.py:396` shows it). Fix (spec → Restore): the restore
   command checks every own bundle above the backup's number is present and opens
   (else refuses with the numbers; `--anyway` restores and warns), then catches up
   itself before the app can start. Tests: a hide made after the backup is back when
   the command ends; a missing own bundle refuses and changes nothing; `--anyway` warns.
   Fixed in `79db14e`. Catch-up runs on the staging copy before the swap. Forced restore
   retains the last known bundle number until all known gaps have arrived.
5. **important** — `services/backup.py:150-174`: pruning unseals and copies every own
   backup (about 1 s of scrypt each, up to ~26 a day, plain copies on disk), cannot
   delete a file it cannot open, and is not in the spec. Fix: prune by name only
   (`backups.to_delete`); delete this machine's just-written file when its read-back
   check fails; drop the tests at `tests/test_backup.py:171-207`. Also (spec): each
   backup and restore first removes `pv-*` temporary folders a crash left in the data
   dir. Tests: pruning opens no file; a failed check leaves no file; a leftover
   temporary folder is removed.
   Fixed in `79db14e`. A Windows mutex protects active staging folders from cleanup by
   another local process.

Nits (fix if trivial): `backup.py:126-129` maps `SameMachineName`/`PassphraseChanged`
to the folder message (use their own text); `adapters.py:169` `"PV-Backup"` as a
constant next to `FOLDER_NAME`; README: if the app opens empty after a restore, use the
moved-aside files (step 4); `vault/internal.py:6` says backup will use the internal read
scope, but it copies the file (update the comment).
Fixed in `79db14e` for the folder constant, README and comment. The backup action
already shows the distinct name or passphrase error. The persisted status still
uses the existing folder error category.
