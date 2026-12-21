# pre9-8: a sealed copy before every push (S1b of `sync-safety.md`)

**Goal**: the newest backup always holds everything this machine has ever sent, so a restore from it
replays nothing of its own.

**Read**: `docs/modules/sync.md` → Slice 6 "A backup", "Keeping copies", "Catching up after a restore"
(all updated for this plan); `backend/apps/sync/services/backup.py`, `transfer.py` (`_push`),
`backend/apps/sync/backups.py`, `adapters.py` (`database_copy`, `backup_owner`, `restore_connection`).
**Approved** (owner, 2026-12-21: full say over backup, sync and restore): the behaviour below. No migration, no
bundle or backup format change, no new dependency.

## 1. `_push` makes the copy first (`services/transfer.py`)
Only when there is something to send (the same test as today; an ask or a give-up alone counts too):
1. read `change_ids, items, recovery` (today's transaction);
2. make a backup (temporary copy, integrity check, seal, write, verify, record, prune: today's `_backup`);
3. compare the unsent change ids **in the temporary copy** with `change_ids`. Not the same set: go back to 1; after the
   third try, return without pushing (the next sync does it) and leave no problem. A copy that does not match is
   compared before it is sealed, so nothing is uploaded for it;
4. write the bundle and mark it, exactly as today.
- A `BackupError` in step 2 does not stop the push: `_backup` keeps its problem as today, the bundle goes out.
- The push takes the backup lock by **waiting**; "Sao lưu ngay" and the timer keep refusing when busy. A backup never
  takes the sync lock, so there is no deadlock: say so in a comment.
- The unsent ids are read from the copy through `adapters` (plain read-only `sqlite3`, like `backup_owner`).
- `backup.py` imports `transfer` today. No cycle, no import inside a function: split `backup.py` into making
  (`backup.py`) and restoring (`restore.py`), and move what both `transfer` and `backup` need (`SyncError`, the
  machine-file claims) into one small module. The names exported by `services/__init__.py` stay.
- `gzip.compress(..., compresslevel=6)`.

## 2. Keeping copies (`backups.to_delete`)
The 3 newest files of this machine are kept whatever their day, besides the 14 days and 12 months.

## 3. Nothing else changes
Restore, catching up and `--give-up` stay as they are. `backup_if_due` stays (a push copy counts as today's).
Add `@sensitive_variables()` to `_hide_rank` in `apply.py` (review nit).

## Tests first
- A push makes one backup before its bundle appears; nothing to send makes none; an ask alone makes one.
- **The point of the slice**, with a real file database (helpers of `test_restore.py`), each: push, lose the live
  database, restore the newest backup, compare **every synced table, the open conflicts and the images' flags** with the
  state before the loss, no own conflict, and the next `sync_now` leaves the other machine's side without a conflict:
  (a) ordinary edits; (b) a record of the laptop edited, sent, sent again on request, then purged; (c) as (b) but sent
  again instead of purged; (d) the laptop deletes a story with images, "Giữ bản máy này", push; (e) both edited, the
  conflict still open; (f) an image hidden with its rev unchanged; (g) a purge with a cascade.
  The three sequences (b), (c), (d) come from the last review. Show that restoring the copy from before them still
  behaves as today (no new assertion on their known limits).
- A crash after the backup and before the bundle: restore gives the state, and its changes are still sent.
- A crash after the bundle and before it is marked: the next sync marks it, no second copy of an ordinary change.
- An edit saved between the read and the copy: the bundle and the newest backup hold the same unsent changes; three edits
  in a row: no bundle, no file in `PV-Backup`, no problem; the next sync sends all.
- The backup folder refuses the write: the bundle still goes out, the backup problem is kept, and the next good push clears it.
- A backup already running: the push waits, then both exist (use an event, no sleep longer than 1 s).
- Pruning: five files today keep the newest 3; a day's newest and a month's newest as before.
- Existing sync tests that only need a push: one shared fake of `database_copy` in the sync `conftest.py`, so the suite
  does not slow down; report its time before and after.

**Checks**: `uv run pytest backend/apps/sync backend/tests/test_outbox_complete.py`, then `scripts/check.py --only` for format,
lint, types, imports. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** the tests above pass and `sync.md` → Slice 6 describes exactly what the code does.
