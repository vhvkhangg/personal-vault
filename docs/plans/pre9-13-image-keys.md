# pre9-13: image keys in the backups (S6a of `sync-safety.md`)

**Goal**: losing a key file in `PV-Media/keys` never loses a picture. Every machine keeps the sealed bytes of every
image key in its database, so each backup holds them, and puts a missing file back by itself.

**Read**: `docs/modules/media.md` → "Keys in the backups, pictures kept on each machine": all of it for the frame,
build only **S6a**, its Model, Code, Privacy and Tests lines, and walk-throughs 4 and 5; "Storage and encryption"
above it. `docs/modules/sync.md` → "A backup".
**Approved** (owner, 2026-12-22): the spec; a new table (additive migration). No new dependency, no change to the
bundle or backup format. `docs/`, `.claude/` are Claude's. **Not in this plan** (S6b): copies of the pictures, the
line "Ảnh: … ảnh, đã giữ đủ…", the 5 GB rule, the timer.

## 1. The table (`media/models.py`, migration `0002`)
- `MediaKey`: `key` UUID primary key ("khóa"), `sealed` BinaryField ("nội dung đã khóa"), `kept_at` ("ngày giữ");
  `verbose_name` "khóa ảnh"; `__str__` the id. Not in admin. `test_outbox_complete`: NOT_SYNCED, "each machine's own
  copy of the image keys".

## 2. The keys (`media/services.py` becomes a package)
- `services/keys.py` (identity cache, own key, kept copies) and `services/pictures.py` (the rest); `__init__.py`
  exports what callers use today. Move first, change after. Tests and the canary that patch `_identities` and
  `_retry_key_after` follow the move; what they check stays.
- `keep_keys(*, now)`: the caller holds the sync folder.
  1. For each `PV-Media/keys/<uuid>.age` with no `MediaKey`: skip any name that is not exactly a UUID plus `.age`, any
     non-file and any file above 10 KB; keep its bytes only if `sync.open_secret` opens them to an image key (new
     `KeyCipher.is_identity(text)`).
  2. For each `MediaKey` whose file is missing: `write_new` the same bytes; `FileExistsError` is fine.
  One failing file never stops the others: log the key id and the error type.
- Own key (`_own_key`): makes a key only when there is no file, no `MediaKey` and no image row naming it. After
  writing the new file, save its `MediaKey` before anything is sealed with it. File missing and a `MediaKey` here, in
  PRIVATE mode: put it back, then use it. PUBLIC mode with a missing file: the fixed `MediaKeyMissing` as today,
  nothing written, whatever is kept.
- Opening: candidates in order, the key in the file, then the kept one (skipped when its bytes equal the file's).
  A picture fails only when no candidate opens it. Each candidate is opened at most once per process (scrypt takes 2 s)
  and a failed open is remembered for 60 s, as today: a damaged picture must not cost a scrypt open at every view.
  File missing and nothing kept → `MediaFileMissing`; otherwise nothing opens → `MediaCannotOpen`.
- Sealing a new picture: the key in the file; if that file does not open, the kept one.

## 3. Hooks (new `sync/hooks.py`, beside `(hide_guards)` in the import-linter layers)
- Pattern: Registry, like `vault/hide_guards.py`: `register(name, *, before_backup, note)`,
  `run_before_backup(*, now)`, `page_notes(*, mode) -> list[str]`. `before_backup(*, now) -> None`;
  `note(*, mode) -> str | None`. `media/apps.py` registers `keep_keys` and `key_note`.
- `sync/services/backup.py` `_backup`: run it once the folder and the keys are known to be there and before
  `_seal_copy`, so the copy holds the new rows. Any exception of a hook is logged by type and the backup goes on; no
  backup problem is kept for it.
- `media/selectors.py` `key_note(*, mode)`: PRIVATE mode only (else None): the number of image rows, trashed entries
  included, whose `key` has no `MediaKey`; 0 → None; else "Chưa sao lưu được chìa khóa của 3 ảnh: Google Drive đang tải
  hoặc thiếu chìa khóa đồng bộ. App tự thử lại ở lần sao lưu tới."
- `MachineStatus.notes: list[str]`, filled in PRIVATE mode only; `machine_change_list.html` shows each in a `<p>`
  after the backup line and its problem.

## Tests first (one line per rule)
- Own key: made → `MediaKey` with exactly the file's bytes; saved before a picture is sealed (a failing picture write
  leaves both the file and the row).
- `keep_keys`: the other machine's file kept, then not opened again on the next run; not openable → not kept, then kept
  once its sync key is there; opens but is no image key → not kept; wrong name, folder, over 10 KB → ignored; no
  `keys` folder → nothing; one bad file does not stop the next.
- Put back: missing file written with the same bytes, for own and other keys; an existing different file and an
  existing `MediaKey` both unchanged; the folder gone → not made again.
- No second key: file gone and `MediaKey` here → same identity goes on (also when no image row is left); file gone, no
  `MediaKey`, a row names it → `MediaFileMissing` as today.
- Two different keys under one id (file ≠ kept): pictures sealed by either open, small and original, in any order.
- File missing: a picture still opens from the kept key, in PUBLIC mode too for a visible image; file damaged: opens,
  and a new picture is sealed with the kept key and opens.
- Cost: with a counting `open_secret`, ten views of a damaged picture open each candidate once.
- PUBLIC upload with a missing file: same answer and nothing written, with and without a kept copy, and with and
  without a hidden image naming the key.
- Backup: the copy opened from the sealed file has the `MediaKey` rows, of a manual, a daily and a push backup; a
  raising hook → the backup succeeds, no problem kept, the log has no path and no key.
- Round trip: add an image, back up, delete the key file and the row, restore, open the image.
- Note: 0 → no line; 3 with the exact text, a trashed entry's image counted; gone after the next backup; PUBLIC → no
  line and `page_notes` empty.

**Checks**: `pytest -n 4 backend/apps/media backend/apps/sync backend/tests/test_outbox_complete.py
backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_migrations.py`,
`pytest -n 2 backend/tests/canary -k "media or sync"`, then the light `check.py` steps. Known sandbox limit:
`test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Risks**: a second key made while the first exists; PUBLIC answers that differ by what is kept; a hook error that
fails a backup.
**The owner can use**: pictures open after a lost key file; the page says when a key is not in the backup yet.
**Done when** a restored backup opens its pictures with `PV-Media/keys` empty.
