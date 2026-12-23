# N4a — Restore without the old database

**Goal.** A dead disk, a damaged database or a new computer: the owner lists the backups and restores one, without setting up sync first and without typing a machine name.
Today `restore_backup` reads the machine from the live database, so exactly then it says "chưa bật đồng bộ" (C9 of `sync-safety.md`). The page with one button is S8; this slice makes the services it
will call, used now through the command. Checked against the code by Codex (2026-12-23). Then N4b (`nsfw-4b-rare-cases.md`).

**Read first.** `docs/modules/sync.md` → Restore, Restore without the old database, Fresh numbers after a restore, Catching up after a restore, The key (S5a).

## The live database is never opened through Django
- `restore_backup` sets `requires_system_checks = []`: Django's model checks run a query on the live file before `handle()` (JSONField), and opening it runs the WAL pragma.
- The live waiting bundle is compared with Drive (`deliver_offline_outgoing` → `read_bundle` → `MigrationRecorder(connection)`) before `restore_connection` is active: do that inside the candidate's connection, after its migration.
- `list_backups()` for the command does not query `Machine` through the ORM: it uses the same offline reading as the restore. The Sync page keeps its answer.
- One test runs the real command (`run_from_argv`, not `call_command`, which skips checks) in a child process on temporary folders, with a file of garbage bytes as the live database, and compares that file's bytes afterwards.

## What stands in for the old database (`sync/adapters.py`, `services/backup.py`)
`offline_machine()` answers one of:
- **known**: exactly one valid machine row can be read. Read it first and on its own: damage in `sync_receivedbundle` or `sync_outgoingbundle` must not turn it into "damaged" (another machine's backups would be offered). Every
  sequence that can still be read counts. A waiting bundle row that is there and cannot be read: go on, and print "Không đọc được một gói đang chờ gửi trong dữ liệu cũ; phần đó chỉ còn trong file before-restore."
- **none**: no file, no `sync_machine` table, or no row. Restore goes on without it.
- **damaged**: SQLite says not a database or malformed, or the row is not valid (more than one, a bad id). Restore goes on without it.
- **locked**: everything else, any `OSError`, `SQLITE_BUSY`, `LOCKED`, `CANTOPEN`, `IOERR`, for the file, `-wal` or `-shm`: stop, nothing changed: "Chương trình khác đang giữ file dữ liệu của app. Tắt nó (hoặc khởi động lại máy) rồi thử lại."
  Judge by `sqlite_errorcode`, not by the text. When unsure it is "locked", never "damaged". Reading a copy when a WAL is there stays.

Without a known machine:
- **Folder**: the kept one; when nothing is kept, or it holds no backup, the first of `drive_finder.candidates()` that holds one. New option `--folder <path>`, for `--list` and restore, wins over both and is refused with a known machine ("Máy này đã có thư mục đồng bộ.
  Đổi nó ở trang Đồng bộ."). Each is checked by `check_folder`; a fixed `SYNC_DIR` stays fixed. A kept folder that cannot be read stops and names the option. Listing keeps nothing; a restore keeps the
  folder (`keep_base_dir`) once it is checked and holds the named backup, before it enters `_one_backup_operation`: `changing_folder()` inside `using_folder()` always refuses.
- None found: "Chưa thấy thư mục Google Drive có bản sao lưu. Mở Google Drive, đợi nó tải xong rồi thử lại, hoặc chỉ rõ bằng --folder."
- **List**: the backups of every machine in `PV-Backup`, sorted by the time in the name, newest first; `BackupFile` gains `machine`. With a known machine: only its own, as today.
- **Keys**: from the key files there. None: "Chưa thấy chìa khóa để mở bản sao lưu. Đợi Google Drive tải xong, hoặc chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ. Đừng bấm “Bật đồng bộ”: máy sẽ thành một máy mới." (never the "turn sync on" message here).
- **Machine**: the one named by the file, checked against the owner inside the copy (name) and its identity file in `PV-Sync` (id). No identity file: refuse, name the file that is missing and say to wait for Drive, or take it back from Drive's trash. Another id in it: refuse.
- `through` is 0; missing own bundles, `--give-up`, fresh numbers and catching up work as today for a copy with another id.

## Before "yes"
- `RestoreChoice` gains `takes_over` and `sets_aside`. `takes_over`: no known machine, **or the copy's id is not the live one's**: "Máy này sẽ trở thành “{machine}”. Chỉ làm vậy khi máy “{machine}” cũ đã hỏng hoặc không dùng nữa: hai máy cùng tên sẽ làm hỏng đồng bộ."
- `sets_aside`, from the file being there: "Dữ liệu đang có trên máy này được cất sang file before-restore, không bị xóa."
- Without a known machine also: "Chỉ khôi phục khi Google Drive đã tải xong thư mục PV-Sync. Gói nào đến muộn hơn sẽ bị bỏ qua." (a bundle of this machine that neither computer has and that shows up after the next push is ignored: known limit).
- `--yes` prints the same lines. "no", or a refusal, leaves the live database and its files as they were. Allowed all the same: removing stale staging folders, delivering a bundle that was already waiting, repairing key files and the ring, the kept folder.
- A copy that cannot catch up because a **peer's** bundle is missing (`tests/test_restore.py:349`): the message adds "Đợi hoặc khôi phục file của máy kia trên Google Drive, hoặc chọn bản sao lưu mới hơn." and does not offer `--give-up`.

## Tests first
1. The states, each from a real file: missing, empty, no table, no row, two rows, bad id, garbage bytes, a page overwritten in `sync_receivedbundle` (still known), in the waiting bundle, in the first pages, a file and a WAL opened without sharing.
2. The child-process test above; a live database with a readable machine row and broken migration tables, and another bundle under the waiting number in Drive.
3. New computer: empty data dir, two machines' backups; restore one → rows equal the backup plus its later own bundles, name and id of the old machine, folder kept, sessions gone; then a sync with the test laptop: both equal, no conflict, no number used twice.
4. Damaged live file: set aside byte for byte, restored. Every refusal changes nothing but what is allowed above.
5. Folder: kept, kept but without backups, gone, `--folder` (each refusal of `check_folder`, with a known machine), fixed `SYNC_DIR`. No keys; no identity file; another id.
6. The texts in each state; `--yes`; same name with another id as a known machine.
Every existing restore test passes unchanged for a known machine.

Run the tests of `sync` and `backend/tests`, then lint, format, types, imports, messages.

**Done when** the tests pass and `--list`, then a restore, work through the real command on a data dir without a database.
**Ask-first**: none (no new format, no migration, nothing deleted). **Never** run with the real settings or data dir: temporary folders only.
