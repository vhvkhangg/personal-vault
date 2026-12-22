# pre9-14: the pictures kept on each machine (S6b of `sync-safety.md`)

**Goal**: every machine keeps its own sealed copy of every picture, by itself, so pictures open with Google Drive
closed or gone, and the sync page says how many are not here yet.

**Read**: `docs/modules/media.md` → "Keys in the backups, pictures kept on each machine": all of it; build **S6b**, its
Code, Privacy and Tests lines, and walk-throughs 1–3 and 6. "Storage and encryption" above it.
**Approved** (owner, 2026-12-22): the spec. No new dependency, table, migration, or change to the bundle or backup
format. `docs/` and `.claude/` are Claude's. **Not in this plan**: writing a picture back to Drive, deleting copies.

## 1. The copies (`shared/files.py`, `media/adapters.py`)
- `shared/files.py` `replace_file(path, data)`: makes the parent folders, writes `.<name>.tmp` beside it, fsync, then
  `Path.replace`. The temporary name is fixed on purpose: what a killed app left is overwritten by the next try, never
  piles up. The caller lets one writer in at a time.
- `media/adapters.py`:
  - `original_path`, `small_path` move here from `services/pictures.py` (the selectors need them); `services` still
    exports both.
  - `class LocalPictures` on `Path(settings.DATA_DIR) / "media"`: `read(rel)`, `names() -> set[str]` (`"2026-12/<file>"`,
    empty when there is no folder), `keep(rel, data)` (one `Lock` for the process, `replace_file`), `has_room()`:
    `free_bytes(DATA_DIR) >= MIN_FREE + LARGEST_SEALED` (5 GB + 31 MB). `local_pictures()` builds it.
  - `free_bytes(path)` (`shutil.disk_usage`) and `monotonic` as module functions the tests replace.

## 2. Keeping and opening (`media/services`)
- New `services/copies.py`:
  - `open_checked(row, sealed, *, small, folder, mode) -> bytes`: `keys.open_sealed`, then the `sha256` of an original;
    `MediaCannotOpen` when it does not match.
  - `keep(row, sealed, *, small)`: nothing without room; an `OSError` is logged (image id and error type, no path) and
    swallowed.
  - `keep_pictures() -> None`, the background run (PRIVATE scope, internal): return when sync is not turned on;
    rows newest first (`-created_at, -id`) with a file not in `names()`, trashed entries included; for each missing
    file, small first: stop when 300 s have passed (`monotonic`) or there is no room; take `media_folder()` anew (a
    `SyncError` ends the run); read, `open_checked`, `keep`. Missing file: skip silently; other `OSError`,
    `MediaCannotOpen`, `SyncError` of one file: log id and type, go on. Before the first file of each key, ask
    `keys.can_open` once per run; no → skip all its pictures without reading them. It never takes `using_folder`.
- `services/keys.py`: `open_sealed(folder=None)` means "the kept key only" (no access to the sync folder);
  `can_open(key_id, *, folder, mode) -> bool`: any copy of the key opens, with today's cache and 60 s wait.
- `services/pictures.py`:
  - `_seal_pictures`: after each file is written to Drive, `copies.keep` the same sealed bytes.
  - `_read_picture`: `sync.machine_key_id()` first (`NotSetUp`). Then the copy here with `folder=None`; opened → done,
    with nothing in the sync folder touched. Not here, `OSError`, `MediaFileMissing`, `MediaCannotOpen` or `SyncError` → read
    from Drive exactly as today (same errors), then `copies.keep` unless the copy here has the same bytes.

## 3. After a sync, and the page
- `sync/hooks.py`: `register(name, *, before_backup, after_sync, notes)`; `after_sync() -> None`; `notes(*, mode) ->
  list[str]` replaces `note`. `run_after_sync()` guards each hook as `run_before_backup` does; `page_notes` too: a hook
  that raises is logged by type and its lines are left out.
- `sync/timer.py` `tick`: `hooks.run_after_sync()` last, after the backup check, also when the sync or the backup failed.
  The button, the command and development never run it.
- `media/selectors.py`: `picture_note(*, mode) -> str | None` (PUBLIC → None) and `page_notes(*, mode) -> list[str]`:
  the picture line, then `key_note`. Counted: every `Media` row; here = both names in `names()`. Exact texts:
  - "Ảnh: chưa có ảnh nào."
  - "Ảnh: 120 ảnh, đã giữ đủ trên máy này."
  - "Ảnh: 120 ảnh, 95 ảnh chưa có trên máy này. App tự tải dần khi đang mở; cần Google Drive đang chạy và có mạng."
  - without room: "Ảnh: 120 ảnh, 40 ảnh chưa có trên máy này. Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải: dọn bớt ổ đĩa,
    app sẽ tự tải tiếp."

## Tests first (one line per rule; new `media/tests/test_copies.py`, the page in `sync/tests/test_image_keys.py`)
- Fixtures: `bind_drive` also sets `DATA_DIR` to a folder beside `folder` (made, never inside it) and `free_bytes` to
  100 GB. No test may write to the shared `pv-test`. Tests that delete or change a Drive file to see its error now also
  remove the copy here; what they check stays.
- Upload: both files here, byte for byte those on Drive; no plain picture on disk; copy fails (`OSError`) or no
  room → image added, opens, no copy; Drive write fails → no image, as today. An upload never replaces a different
  kept `MediaKey` (file ≠ kept).
- Opening: not here → from Drive and kept, small and original, PUBLIC mode too; keeping fails → still shown; here →
  opens with `SYNC_DIR` None, with the folder gone, and with a `MediaFolder` that raises on any call; machine not set
  up → `NotSetUp`. Not here and the folder gone → today's errors. Hidden id → the same 404 with a copy here.
- Damaged copy here, and one holding another image's bytes: Drive's is shown and replaces it; Drive's damaged too →
  `MediaCannotOpen`, copy untouched; Drive's gone → `MediaFileMissing`. Kept key missing → opens from Drive, and an
  identical copy is not written again.
- Run: newest first, small before original (order of reads); stops after 300 s, goes on at the next run; the room just
  under and just over, in a run and in an upload; a missing file, an unreadable one, a wrong `sha256` → skipped, the
  next kept, tried again next run; a key that does not open → no picture of it read, the other key's kept, then kept
  once the key opens; a trashed entry's image kept; nothing missing → Drive not read; not turned on or folder gone →
  returns quietly; logs hold no path and no key.
- Folder: during a run `change_folder`'s lock is free, and the next file comes from the new folder.
- `replace_file`: new, replaced, a left `.tmp` overwritten, a failed write leaves the old file.
- Timer: sync → backup → hook; runs after a failed sync and a failed backup; a raising hook never ends the timer.
- Page: each text with its numbers (one file of two missing counts as not here), a trashed entry's image counted, the
  picture line before the key line, no image → one line, not turned on → none, PUBLIC → `[]`, a raising hook → the page
  opens without its lines. Canary: PUBLIC answers unchanged with copies here.
- `test_outbox_complete`: `keep_pictures` in NOT_WRITES, "this machine's own copies of the pictures".

**Checks**: `pytest -n 4 backend/apps/media backend/apps/sync backend/apps/location backend/apps/vault/tests/test_stale_admin.py
backend/shared backend/tests/test_outbox_complete.py backend/tests/test_architecture.py backend/tests/test_owner_text.py`,
`pytest -n 2 backend/tests/canary -k "media or sync"`, then the light `check.py` steps. Known sandbox limit:
`test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Risks**: a copy that hides a Drive error the owner should see (the count and the Ảnh list still tell); a run that
downloads the same files forever; tests that write outside their own folder.
**The owner can use**: the line on Đồng bộ → Máy này; pictures that open with Google Drive closed.
**Done when** a picture added on one machine, kept by a run on the other, opens there with the sync folder gone.
