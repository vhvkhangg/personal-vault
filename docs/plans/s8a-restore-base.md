# S8a — One app at a time, and a restore that survives being cut off

**Goal.** The ground for the restore page (S8b): only one program uses the data at a time, a restore stopped at any moment never leaves the computer without its data, and what a restore tells the owner is ready for a page as well as for the command. Checked against the code by Codex (2026-12-23).

**Read first.** `docs/modules/sync.md` → Restore from the app (S8): One program at a time, A restore cut off; Restore without the old database; Fresh numbers after a restore.

## 1. One program at a time (`apps/sync/adapters.py`, `config/wsgi.py`)
`app_is_running()` asks the port. On Windows two waitress servers can listen on one port, two starts can pass the question together, and the restore page will hold the port itself.
- A lock file `app.lock` in the data dir, locked with `msvcrt.locking` for as long as the process lives (Windows frees it when the process ends in any way). Behind a small adapter. Its content means nothing; it is never deleted.
- `config/wsgi.py` takes it before the timer starts, where `SYNC_AUTOMATIC` is on; when another process holds it, it ends with exit code 12 and one Vietnamese line.
- `restore_backup` takes it for the whole restore (`_require_stopped_app` twice becomes one held lock); taken by another process → the message of today. In a process that already holds it (S8b) it goes on.
- `app_is_running()` and its port probe go; `APP_PORT` stays only if something else needs it.

## 2. A restore cut off while it swaps files (`install_restore`)
Renaming the database, its `-wal` and its `-shm` are three steps. A power cut after the first leaves no database, and a `-wal` that SQLite could replay into a new one.
- Before the first move, a marker file beside the database with the stamp, written and flushed; removed after the last move, and after a rollback that put everything back.
- `finish_cut_off_restore()`: no marker → nothing. The database is there → the swap ended or never began: remove the marker. It is not there → move the files of that stamp back, then remove the marker. A move that fails leaves the marker and raises.
- Called first by the restore and the list of backups, and by S8b before anything looks at the database.
- In the command it says one line: "Lần khôi phục trước bị dừng giữa chừng; dữ liệu cũ đã được đặt lại."

## 3. What a restore says (`services/backup.py`, the command)
- The sentences of the command's `_announce` move to `restore_notes(choice) -> list[str]`; the command prints them. The one about own bundles says that every bundle from the first missing one on is dropped, also those that can still be read: "Bỏ hẳn các gói từ 000005 trở đi của máy này, kể cả gói vẫn đọc được."
- `_refuse_incomplete` raises `MissingOwnBundles(BackupError)` with the numbers; its text and every other `BackupError` name no command or option. The command adds its hints (`--list`, `--folder`, `--give-up`) itself, so its output keeps saying what it says today.

## Tests first
- Lock: a second process is refused and gets the lock once the first one is killed; the restore command is refused while another process holds it, and holds it while it waits for "yes"; `config/wsgi.py` with automatic sync ends with 12.
- Cut off: stop after each step of the swap, the first and the last included (raise something that is not an `OSError`, so no rollback runs). Then `finish_cut_off_restore()` leaves either the old database with every row it had, also those only in the `-wal`, or the restored one, and no marker; the same twice changes nothing. A set-aside file of an earlier restore is never touched.
- Texts: the command's output for each state as before; no `BackupError` text of the services contains `--`.

Run the tests of `sync` and `backend/tests`, then lint, format, types, imports, messages.

**Ask-first**: none. **Done when** the tests pass. **Never** run with the real settings or data dir.
