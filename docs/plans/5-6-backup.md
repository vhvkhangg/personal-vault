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
