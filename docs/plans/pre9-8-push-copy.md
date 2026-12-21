# pre9-8: a sealed copy with every push (S1b of `sync-safety.md`)

**Goal**: the newest backup is this machine exactly as it was after its last bundle, so a restore from it replays
nothing of its own.

**Read**: `docs/modules/sync.md` → Slice 6 "A backup", "Keeping copies", "Catching up after a restore" (updated for this
plan), Slice 8 (giving a bundle up); `backend/apps/sync/services/backup.py`, `transfer.py`, `lost.py` (`recovery_push`,
`mark_pushed`, `declare_give_up`), `backups.py`, `adapters.py` (`database_copy`, `restore_connection`).
**Approved** (owner, 2026-12-21: full say over backup, sync and restore): the behaviour below. No migration, no
bundle or backup format change, no new dependency.

## 1. The push (new `services/push.py`)
Move `_push`, `push`, `sync_now` and what only they use out of `transfer.py`; `push.py` imports `transfer` and `backup`,
neither imports it (today `backup` imports `transfer`: no cycle, no import inside a function). Names it needs from
`transfer` lose their underscore. The names exported by `services/__init__.py` stay. Then:
1. nothing to send in the live database: exactly as today, no copy;
2. copy the database to the staging folder and check it (today's `_seal_copy` steps);
3. with this thread's ORM on the copy (`restore_connection`, given a name that fits both uses): in one transaction read
   recovery, change ids and items, choose N, make the bundle bytes, and record the push there: `mark_sent`,
   `mark_pushed`, `sequence`, `last_push_at`, and the backup's own name and time;
4. seal that copy into `PV-Backup`, verify and prune as today;
5. write bundle N; 6. record the push in the live database, as today, with the ids and recovery read in step 3.
- Reading and recording are one function each, used on the copy and on the live database.
- `BackupError` anywhere in 2–4: its problem is kept as today, then read from the live database and push as today.
- The backup lock: the push **waits** for it and holds it for 2–4; "Sao lưu ngay" and the timer still refuse when
  busy. A backup never takes the sync lock, so no deadlock: say so in a comment.
- The backup's time is taken after the lock is held; when that second's name exists, try the next second.
- `VACUUM INTO` cannot run in a transaction: the push stays outside any, as today.
- `gzip.compress(..., compresslevel=6)`.

## 2. After a restore (`restore_catchup` and `restore_catchup_giving_up`)
When the restored `Machine.sequence` is higher than every own file in `PV-Sync`: `declare_give_up(highest + 1, asked_at=None)`,
so the next push carries what those numbers held. Nothing else changes: own files above the number are replayed as today.

## 3. Keeping copies (`backups.to_delete`)
The 3 newest files of this machine are kept whatever their day, besides the 14 days and 12 months.
`backup_if_due` stays (a push copy counts as today's). Add `@sensitive_variables()` to `_hide_rank` in `apply.py` (nit).

## Tests first
- One backup per push, written before its bundle; nothing to send: none; an ask alone: one.
- **The point of the slice**, with a real file database (helpers of `test_restore.py`). Each: push, lose the live database,
  restore the newest backup, then compare every synced table, the outbox, `GiveUp`, the open conflicts and `Machine.sequence`
  with the live database just after the push; no receipt of an own bundle; `sync_now` sends nothing:
  (a) ordinary edits; (b) a record of the laptop edited, sent, sent again on request, then purged; (c) as (b) but sent
  again instead of purged; (d) the laptop deletes a story with images, "Giữ bản máy này" (the images travel with an
  unchanged rev); (e) both edited, the conflict open; (f) an ask of ours not answered yet, and a send-back made.
- Stopped after the backup, before the bundle: (a) the app goes on: the same number, one bundle, nothing lost; (b) restored
  from that backup: the next push gives that number up and carries its records; the laptop applies them without a conflict.
- Stopped after the bundle, before it is recorded: as today (existing tests).
- An edit saved while the copy is sealed: not in the bundle, not in the backup, still unsent, sent by the next push.
- While the copy is in use, another thread that reads and writes through the ORM uses the live database.
- The backup folder refuses the write, and the copy is damaged: the bundle goes out from the live data, the problem is kept, the
  next good push clears it.
- A backup already running: the push waits, then both exist (events, no sleep over 1 s). Two in one second: both exist.
- Pruning: five files today keep the newest 3; a day's and a month's newest as before.
- Existing tests that run in a transaction cannot `VACUUM INTO`: a shared fake of `database_copy` in the sync `conftest.py` that
  writes `connection.connection.serialize()` to the path (it sees the open transaction; `Connection.backup()` would wait
  for ever there). Report the suite's time before and after.

**Checks**: `uv run pytest backend/apps/sync backend/tests/test_outbox_complete.py`, then `scripts/check.py --only` for format,
lint, types, imports. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** the tests above pass and `sync.md` → Slice 6 describes exactly what the code does.
