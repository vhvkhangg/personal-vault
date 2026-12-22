# pre9-16: a restore with no readable database (S7b of `sync-safety.md`)

**Goal**: a backup can be restored when the current database is damaged or gone, and on a new computer; a file that is
only in use stops the restore; the app then asks the other machine by itself for what may be missing.

**Read**: `docs/modules/sync.md` → "Restoring keeps hides, and works without a readable database": all of it; build
**S7b** (the state table, "Without a readable database", the remaining texts and refusals, its Tests). Then "Lost on the
way" (Slice 8), "Fresh numbers after a restore", "The folder is kept by the app" and "Which path is accepted" (S5b).
**Approved** (owner, 2026-12-22): the spec. No new dependency, model, migration, or change to the bundle or backup
format. One new local file, `machine-name.txt`, in the data dir. `docs/` and `.claude/` are Claude's.
**Not in this plan (S8)**: a page, a restore while the app runs, `PV-Sync` gone for good.

## 1. The state of the current database (`adapters.py`, `services/backup.py`)
- `adapters.offline_machine() -> OfflineMachine | None` always reads through `current_copy()`, and says why it cannot:
  - `None`: no file, or a sound database with no `sync_machine` table or not exactly one row;
  - raises `CurrentDamaged`: a 0-byte file, SQLite "not a database" or "corrupt" (`sqlite_errorcode`), the integrity check,
    an `OSError` whose `winerror` is 23, 1117, 1392 or 1393;
  - raises `CurrentInUse`: any other `OSError` or SQLite error, a locked one included. A full disk (`ENOSPC`, winerror 112) has its own
    exception and text, here and where the backup itself is unpacked.
- `_read_current` (S7a): the integrity check and a failing `migrate` now mean damaged, not a refusal; a failure in
  `carry.read_current` or a module hook still refuses, as in S7a.
- One frozen dataclass decides once, before anything is written, what the restore does: `carry over`; or `ask`, with whether the
  current data is damaged, whether a file is there, and whether this computer knows the machine. By name and id: same
  both → carry over; same name, another id → ask; another name → the refusal of today, unless the current machine
  never sent (`sequence` 0) → none.

## 2. The machine and the folder
- `machine-name.txt`: `adapters.kept_machine_name()` (None when missing or not matching `MACHINE_NAME_PATTERN`; an
  `OSError` counts as None) and `keep_machine_name(name)`, written whole with the helper `shared/sync_folder.py` already has (share it, do
  not copy it). Called after a backup succeeded, when it differs, and after a restore; a failure is logged by type and stops neither.
- `list_backups(*, folder=None) -> list[BackupFile]` (`BackupFile` gains `machine`): the machines allowed are the current one;
  with no readable database the kept name's; else every one in `PV-Backup`, by name, newest first. It never touches the
  Django connection: opening it would create an empty database file where there is none.
- The folder: in use → that one (`--folder` naming another: refused); none, or `FileNotFoundError` → `--folder` through
  `check_folder`, else the first `drive_finder` candidate that passes `check_folder` and has a backup name in `PV-Backup`. Everything the
  restore calls (`sync_folder`, `backup_folder`, `read_key_sources`, …) goes through `chosen_base_dir`: a context
  manager in `adapters` makes it answer the chosen folder while the restore runs, with nothing written. After "yes", before the swap:
  `keep_base_dir`; not writable → `FolderNotSaved`'s text and no restore. After the swap: the ring (`store_ring`).
- `_check_schema` no longer needs a local id: the identity file must be there and ours, unless the current database has the same
  id (as today). Its text is the new one of the spec.
- The backup file's own name gives the machine; `prepare_restore` still checks it inside.

## 3. Asking (`services/carry.py` or `lost.py`)
`ask_others(*, now) -> list[str]`, on the caught-up copy, when nothing was carried over: every other machine with a
bundle file in the folder or a `ReceivedBundle` row: `GiveUp` open from `max(1, last_received_sequence)`, or the lower number
already open, `asked_in` null. Names sorted, for the text. The answer needs no new code: the other machine declares from
that number, and `give_up_received` closes the request.
`selectors._problems`: an open request to another machine whose problem line is not shown as "đã nhờ…" gets the spec's
line, no button, `seen_at` = `asked_at`.

## 4. The command
`--folder`; `RestoreChoice` carries what the lines need (damaged, a file is there, asked machines, machine known). Lines and refusals: the
spec's exact words and order; "Dữ liệu hiện tại…" only when a file is there. `--list` shows the same columns.

## Tests first (new `sync/tests/test_restore_no_database.py`; helpers of `test_restore.py`, `test_carry_over.py`, `laptop.py`)
- State, one test per row: garbage bytes, 0 bytes, a page overwritten (integrity check), a failing migration, each damage
  `winerror` → goes on, the file moved aside byte for byte; `PermissionError`, `winerror` 32 and 33, an unknown `OSError`, SQLite busy →
  refused, every file as before, no temporary directory; no file; a WAL alone; no table; no row; another machine that sent →
  refused as today; another that never sent → goes on. Full disk → its text.
- No query on the default connection before the staging copy is open, and no `vault.sqlite3` made by `--list`, a refusal or an "Đã hủy".
- End to end with the test laptop: laptop hide applied here, its file gone, database damaged, restore an older backup →
  the first push carries the ask; the laptop's own code answers from that bundle; the entry is hidden, the request closed,
  both sides equal, no conflict. Nothing missing → the same, closed, no record changed. Several bundles missing at the end. A copy
  that already had a lower open request. No other machine, or only an identity file → no request, no line.
- Machine: name file written by a backup, by a restore, not rewritten when equal, unwritable → backup still succeeds; with it only
  that machine listed and accepted; missing, empty, "../x" → all, in order, and the warning line.
- Folder: in use and there; `--folder` the same, another; in use but gone → found one, given one; unreadable → folder error;
  inside the data dir or the vault → refused; found but with no backup → skipped; nothing kept on a refusal or "no"; kept, and the ring
  filled, after success; a new computer with an empty key store opens the backup with the key file.
- Then `sync_now` right after a restore on a "new computer" works and no number is used twice.
- The page line: with and without a problem of that machine, gone after the answer, PRIVATE only. Command: every line, in each
  of the cases, exact; no id, name or `CANARY-PRIVATE` in the output or logs.

**Checks**: `pytest -n 4 backend/apps/sync backend/apps/media backend/shared backend/tests/test_outbox_complete.py
backend/tests/test_architecture.py backend/tests/test_owner_text.py`, `pytest -n 2 backend/tests/canary -k sync`, then the
light `check.py` steps.
**Risks**: a file in use taken for a damaged one (recent hides lost for nothing); an empty database file created on the way; the
wrong folder kept; a request that never closes; two machines under one identity (the warning is the only guard).
**The owner can use**: the restore command after a disk failure and on a new computer.
**Done when** a damaged database is replaced by an older backup and the laptop's hide comes back by itself.
