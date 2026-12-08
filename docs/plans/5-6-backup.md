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
Round 4 of `b8e6100` (gate green, 375 s; migration 0008 fine). Round 2's findings 1, 2,
4, 5 and 6 are fixed and tested. The spec was amended again (`docs/modules/sync.md` →
Slice 6: Restore, Catching up, Tests, Deferred; owner, 2026-12-08): **`--anyway` is
removed** (a lost bundle is now slice 7). Build to the new text. No new ask-first item.

1. **important** — `records.py:89-94` (`unsent_items(own_machine=...)`), used at
   `services/transfer.py:163`: every local change to a record with an open own conflict
   is held back from push with no limit, hides included. Restore, a newer local edit
   that turns an own bundle into a conflict, then the owner hides that record: the
   other machine keeps it PUBLIC until the conflict here is resolved. Fix: push never
   holds a change back (remove the filter). Test: that sequence → the next push carries
   the hide and the other machine no longer lists the record in PUBLIC mode.
2. **important** — remove `--anyway` and everything only it needs: the option in
   `restore_backup`, `allow_incomplete`, the `abandoned` set, `resume_after_loss`,
   `all_unsent_ids`, the second `defer_own=False` pass if nothing else needs it, the
   forced-restore warning and its tests. A missing or unreadable own bundle makes the
   restore refuse with the numbers, as now. README step 2: drop `--anyway`; add "wait
   until Google Drive shows `PV-Sync` fully synced before restoring". (This also closes
   two privacy findings: restored unsent changes marked sent though the given-up bundle
   was the only one carrying them, and the other machine waiting at a given-up number.)
3. **important** — `services/apply.py:409-420, 431-439` (`_shares_replay_conflict`, the
   `if protected:` rollback): a peer bundle is still rolled back whole, and every later
   peer bundle waits, when one of its changes conflicts while the slot holds an own
   change. Reachable without `--anyway`: R at b on both; desktop h1, laptop p; on the
   desktop the owner keeps its version (k, based on p, pushed as s+2); restore a backup
   taken before that; s+1 writes h1, s+2 is held; the laptop's p (base b) conflicts and
   blocks the laptop's stream. Fix (spec → Catching up): such a peer change leaves the
   slot as it is, its hide applies at once (`hide_as_there`), it is skipped here, and
   the bundle applies; drop the peer half of `_shares_replay_conflict` and the rollback
   for peer bundles (keep the own half only if a test still needs it). Never let the
   peer change replace the slot (an own hidden version would be un-hidden). Test: that
   scenario → the laptop bundle and the next one apply, one own conflict open, no
   problem shown.
4. **important** — `services/apply.py:172-187` with `vault/replica.py:245-249`: the
   time cut also limits the STALE check. A bundle written just before a crash (never
   marked sent), then an edit of the same record, then sync → an own BOTH_EDITED
   conflict against the owner's older version. Fix: STALE from the full own history
   (no time limit); keep the time cut for `based_here` and `covered_ids` only. Test:
   write a bundle without marking it sent, edit the record, sync → no conflict, the
   edit is pushed.
5. **important** — `vault/services/entries.py:15, 53-57`: `vault` imports
   `apps.sync.selectors` (a vault ↔ sync cycle; `docs/architecture.md` has `vault`
   depend only on `shared`). Fix (spec → Catching up): a small hook in `vault`
   (Registry, like the search sources) that `sync` registers in `AppConfig.ready()`;
   an architecture test that `vault` imports no other app.

Nits (fix if trivial):
- `apply.py:566`: `_hide_from_waiting` replaces the saved `pending_hides`; merge
  instead (`saved | found`, NSFW by OR), since a recomputation can come out smaller.
- `apply.py:553-575, 485-492`: waiting bundles are decrypted inside write transactions,
  possibly twice per sync; read outside the `atomic`, scan once per `apply_received`.
- `vault/replica.py:344-345`: when the entry here is already PRIVATE, `apply_hide`
  does not copy an incoming NSFW flag (a saved hide does); copy it too.
- `vault/services/entries.py:58-59`: a refused unhide returns silently; raise a domain
  error with a fixed text.
- `adapters.py:268-272`: `_offline_machine` still reads `restore_through`; delete.
- `tests/test_apply.py:38-77`: add "here PRIVATE" through a module default, and a
  saved hide for a missing record applied when a later bundle creates it.
