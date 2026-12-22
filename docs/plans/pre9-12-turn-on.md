# pre9-12: turning sync on from the page, folder kept in the app (S5b of `sync-safety.md`)

**Goal**: the owner turns sync on with one button on admin → Đồng bộ → Máy này: the app finds the Google Drive
folder, proposes the machine's name, keeps the chosen folder itself, and lets the owner change both safely.

**Read**: `docs/modules/sync.md` → "Turning on from the page (S5b)" (every rule and text; copy the texts
exactly) and "The key (S5a)"; `docs/modules/media.md` → walk-through 7.
**Approved** (owner, 2026-12-21, `sync-safety.md`): the design, `PV_SYNC_DIR` dropped, a labels-only migration.
No new dependency. `docs/`, `.claude/`, `.env.example` are Claude's.

## 1. The kept folder (new `backend/shared/sync_folder.py`, `config/env.py`, `settings/prod.py`, `adapters.py`)
- `shared/sync_folder.py`, standard library only (apps may not import `config`; the guard hook imports `env`):
  `SYNC_FOLDER_FILENAME = "sync-folder.txt"`; `parse_full_path(text) -> Path | None` (absolute, no control
  character); `read_sync_folder(data_dir) -> Path | None` (`utf-8-sig`; missing file, bad UTF-8 or not a full
  path → None; any other `OSError` surfaces); `write_sync_folder(data_dir, folder)` (temporary file, then
  `os.replace`); `folders_overlap(a, b)` and `is_same_or_inside(path, directory)`, moved out of `env`'s check.
- `env.prod_sync_dir()` keeps its name and returns `read_sync_folder(prod_data_dir())`; `check_folders_apart`
  uses `folders_overlap`. Its message: "Thư mục đồng bộ (trong file sync-folder.txt) và thư mục dữ liệu
  (PV_DATA_DIR) không được trùng hay nằm trong nhau, vì dữ liệu chưa khóa sẽ lên Google Drive. Xóa file
  sync-folder.txt trong thư mục dữ liệu, hoặc sửa PV_DATA_DIR trong file .env, rồi mở lại app." `prod.py`:
  `SYNC_DIR` stays None (kept by the app); the check stays before the secret key; an `OSError` →
  `SystemExit("Không đọc được file sync-folder.txt trong thư mục dữ liệu. Đóng chương trình đang mở file đó rồi
  mở lại app.")`.
- `adapters.chosen_base_dir()`: `settings.SYNC_DIR` when set (fixed), else `read_sync_folder(DATA_DIR)`.
  `adapters.sync_base_dir()`: the same, but an app-kept folder that is not a directory raises
  `FileNotFoundError`. `sync_folder()` and `backup_folder()` build on `sync_base_dir()`.
- Callers: a raised `OSError` is the folder error everywhere, never "no folder" and never a traceback. In
  `read_key_sources` it gives `folder_readable=False`, and `to_keys` must then have no sealing key (today
  `base=None` means "seal with the first key"). One helper in `transfer.py`, `require_folder() -> SyncFolder`
  (`NoSyncFolder` / `SyncFolderFailed`), replaces the repeated `if folder is None: raise NoSyncFolder`. Look at each
  remaining `adapters.sync_folder()` (`check_sealing_passphrase`, `check_folder_passphrase`, `read_ahead_others`,
  `apply_received`) and `backup._folder`.
- Media: a sync service `base_dir() -> Path` (same two errors) for `media.adapters.media_folder`;
  `picture_problem` and the media API answer `SyncFolderFailed` as they do `NoSyncFolder`.

## 2. Finding Drive (`adapters.py`)
- `DriveFinder` Protocol, `drive_finder` instance, `candidates() -> list[Path]` in the spec's order:
  `os.listdrives()`, `GetDriveTypeW` (skip remote 4 and CD 5), an `OSError` on one drive skips it. The pure part
  is separate (`drive_candidates(drives, home)`), tested on temporary folders. An autouse fake that finds nothing
  in `backend/conftest.py`: no test may ever look at or write to a real Drive.

## 3. Services (new `services/folder.py`; `services/setup.py`)
- `accepted_folder(raw: str) -> Path`: the spec's path rules, one `SetupError` subclass per message; fixed
  `SYNC_DIR` → only that folder (`FixedFolder`).
- `folder_choices(*, extra: Path | None = None) -> FolderChoices`: `folders: list[FolderChoice(path, text)]`
  (`extra` first; the fixed folder alone when set; a folder already in `sync-folder.txt` before the finder's) and
  `proposed_name` (not claimed in any of them). Texts: the spec's table. Writes nothing.
- `turn_on(*, folder: Path | None = None, name: str | None = None, now)`: None → the folder in use, else the
  finder's first, else `NoSyncFolder`. Order as the spec; `read_key_sources(base)` and the identity check take the
  given folder. `NameTaken` for a claimed name. An existing machine with a different folder goes through the
  rules below. `change_folder(*, folder, now)` shares the same checked core; do not copy it.
- Changing: `Machine.sequence > 0` → the folder must hold `<name>.machine.age` that opens with the ring plus that
  folder's key files and gives this machine's id, else `NotThisMachineFolder` (not openable →
  `PassphraseChanged`, unreadable → `FolderUnreadable`). `sequence == 0` → refused with `PicturesInOldFolder`
  while the outbox has a `media.media` change that is not a delete and the folder in use is readable.
- Both hold the sync lock (`SyncBusy` when taken); move the lock where `push` and `setup` can both import it.
- `set_machine_name` also refuses `NameTaken` (its own current name is fine; no folder chosen → no such check;
  unreadable → the folder error).
- Texts changed: `NoSyncFolder`; `FolderUnreadable` "chạy lại" → "bấm lại"; `BackupProblem.FOLDER` "Không đọc,
  ghi hoặc dọn được thư mục sao lưu trong thư mục đồng bộ." (migration `0019`, labels only). No owner text
  mentions `PV_SYNC_DIR`: add it to `FORBIDDEN_OWNER_TERMS`.
- `sync_setup --folder` (help "Thư mục đồng bộ (để trống để app tự tìm).") through `accepted_folder`.

## 4. The page (`selectors.py`, `admin.py`, new `forms.py`, templates)
- `MachineStatus`: `folder` (path; PRIVATE only), `folder_state` (none / ok / gone or unreadable), `key_text`
  (the spec's five), `folder_fixed`, `can_rename`. A gone folder still renders the whole page.
- No machine: `machine_change_list.html` shows the turn-on block instead of the status, sync and backup lines:
  radio "Thư mục" with each text, "Tên máy này" (help "Để máy kia nhận ra máy này. Ví dụ: laptop-7f3a9c."), "Bật
  đồng bộ", link "Tìm lại", and the second form "Dùng thư mục khác" ("Đường dẫn thư mục", help "Dán đường dẫn, ví
  dụ E:\Dong bo\PersonalVault.", button "Xem thư mục này"; not when the folder is fixed).
- Admin views, each PRIVATE only (`PermissionDenied` like the others): `turn-on/`, `look-folder/`, `rename/` POST;
  `folder/` GET (choice page, button "Dùng thư mục này") and POST. The choice block is one shared include.
  `look-folder/` writes nothing and renders the page it came from with that folder first and chosen. A refusal
  renders the same page with its message and what the owner typed; success redirects with the spec's message.
- "Lần đồng bộ đầu tự chạy trong 15 phút tới; …" only when `SYNC_AUTOMATIC` is on; else "Bấm “Đồng bộ ngay” để
  đồng bộ lần đầu."

## Tests first (one line per rule)
- Kept folder: written, read back with Vietnamese and spaces, BOM accepted; missing, relative or broken → None;
  unreadable surfaces; replaced whole; a restored database keeps this computer's folder.
- Fixed `SYNC_DIR`: the file neither read nor written, another folder refused.
- Chosen folder gone, or `sync-folder.txt` unreadable: sync, push copy, daily backup, a new picture, a picture read
  and the read-ahead of hides stop with the folder error, nothing sealed, **the folder not made again**, the
  problem kept, the page renders.
- Start: overlap and unreadable file each exit with their message before the secret key.
- Finder: order, `PersonalVault` first, both names, home, network and CD drives skipped, a failing drive skipped,
  nothing created.
- Each path rule with a pass and a fail, quotes and spaces dropped; every refusal leaves files, ring, database and
  `sync-folder.txt` as they were.
- Each row of the text table; two machines in name order.
- Turn on by POST: first machine (folder, key file, kept folder, machine, ring); second machine joins; typed
  folder looked at first, then used; no Drive → the text and the field; stopped after the key file → pressing
  again finishes with the same key; each S5a refusal shows its text and keeps the typed values.
- Name: prefilled, trimmed and lower-cased, empty → proposed, taken → refused, the proposal avoids claimed names;
  rename before the first bundle, refused after, taken refused; two machines with one name get out by renaming.
- Change folder: before the first bundle any; with a picture refused, and allowed when the old folder is gone;
  after it only one with this machine's name and id (missing, other id, no key, unreadable each refused); moved
  folder → the next sync goes on with the next number; no data copied or deleted; the same folder → no change.
- A sync running → `SyncBusy` for both. Key text: each of the five states; nothing written by a GET.
- PUBLIC mode: every new URL refuses or redirects as the existing ones, no path in the response; no path in the
  logs (caplog), no key on any page; GET on a POST-only view → 405; CSRF enforced.
- `sync_setup --folder`: used; refused path → its message; without it, the folder in use, then the first found.

**Checks**: `pytest -n 4 backend/apps/sync backend/apps/media backend/shared backend/tests/test_settings.py
backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_migrations.py
.claude/hooks/tests`, then the light `check.py` steps. Known sandbox limit:
`test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Risks**: a caller that takes a gone folder for "none"; a test that reaches the real Drive.
**The owner can use**: turning sync on, renaming and changing the folder, all from the page.
**Done when** nothing reads `PV_SYNC_DIR`, both machines turn on from the page alone, and no path makes a gone
folder again or leaves the data without its key.
