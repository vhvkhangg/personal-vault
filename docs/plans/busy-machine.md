# A busy machine is not a damaged file

Goal: when the computer is busy, a sealed file that is fine is tried again, and is never called damaged or short of a key.
A wrong key and a damaged file are told as today, at the first answer that is not this refusal. No migration, dependency, sync format or privacy change.
Spec: `docs/modules/sync.md` → Slice 2, "Use cases" and the paragraph on the cipher adapter.

## Why (verified in the source of pyrage 1.4.0 and age 0.12.1)
At each opening age times a tiny scrypt (about 1 ms), takes from it the work factor that would last 1 s here, and refuses a file whose
factor is more than 4 above that. Ours are sealed with about 20, so a tiny scrypt slowed to about 31 ms refuses them. pyrage gives one type,
`DecryptError`, for everything; this refusal alone has a text that starts with "Excessive work parameter for passphrase." (always English:
pyrage never selects a language). A damaged factor in the header gives the same text and would for ever, so the factor is looked at too.
Measured with a test run going (20 s each, a try every 0.1 s): refusals come in runs, the longest 6.7 s; one try costs 4 ms, at worst 2.3 s.

## Code (`backend/apps/`)
1. New `sync/errors.py`: `SyncError` moves here from `services/secrets.py` (which imports it; every present import keeps working), and
   `MachineBusy(SyncError)` with `public_message` = "Máy đang quá bận nên chưa mở được tệp đã khóa. Đợi một lát rồi thử lại."
   Export `MachineBusy` from `sync/services/__init__.py`.
2. `sync/adapters.py`, `AgeCipher.decrypt`: on this refusal, when the factor in the file's header is at most `MAX_WORK_FACTOR = 22` (age itself seals
   for about 1 s of work, 20 here; 22 already takes 4 GiB), wait `BUSY_WAIT_SECONDS = 0.1` and try again; once `BUSY_SECONDS = 60` have passed
   (`time.monotonic`) raise `MachineBusy`. A higher factor, or no such header: `CannotOpen` at once. Any other `DecryptError`: `CannotOpen` at once,
   as now. The `Cipher` docstring names the new error. `unseal` lets it through: it never goes on to the next key.
3. `sync/bundle.py` `_open` and `sync/services/secrets.py` `_opened_with` let it through as they are: do not catch it there.
4. `sync/services/backup.py`: `MachineBusy` becomes `BackupBusy(BackupError)`, same text, `problem=BackupProblem.UNEXPECTED` ("…thử lại bằng nút"),
   in `_opened`, where `_seal_copy` claims the owner (now `FOLDER`, which would blame the folder) and in the check below. The other places that turn a `SyncError` into a
   `BackupError` already keep its text.
   `_seal_copy` checks before it writes: open the sealed bytes in memory and compare with the copy, then `write_new`, read the file back and compare it byte for byte with the
   sealed bytes. So a busy machine leaves no unchecked file and nothing has to be deleted; a file read back otherwise is deleted with `CHECK_FAILED`, as today.
   Before a restore is installed, `media` `keep_old_keys` adds the image keys only the old database has, and swallows a `SyncError`: the restore would say "done" without a good key. There let
   `MachineBusy` out (before its broad `except`), let it out of `hooks.run_before_install` (that hook only; the others stay guarded), and make it `BackupBusy` in `_add_from_old_database`.
   `keep_keys` before a backup stays as it is: the key file is still in the folder and the next backup keeps it.
5. "Not known" must not hide it: `is_bound_to_folder` in `sync/services/folder.py` answers False on any `SyncError`, which would skip the check that the new
   folder is this machine's; let `MachineBusy` through there. `folder_choices` only previews, and also draws the page that shows the refusal: it catches
   `MachineBusy` and takes the machine as bound (the careful text), so that page never fails. In `sync/services/setup.py` the same `except SyncError` only decides whether renaming is offered: leave it.
6. `media/services/pictures.py`: `picture_problem` also catches `sync.MachineBusy`, else the picture's admin page fails; `_open_picture` lets it out before its broad `except`, else a good
   copy here falls through to the folder, for a second minute or a false "file missing". A busy opening is not a failed one: `_open_copy` must not
   start its one-minute wait (it does not, as long as only `MediaCannotOpen` is caught).
7. `sync/services/apply.py` `_apply_bundle_with` opens the bundle inside its transaction, which holds SQLite's write lock (others wait 20 s, then fail): open it before
   the transaction, as `_push` already seals outside one. The check of `applied_at` and of the items stays inside.

## Tests first (synthetic data; a fake clock and sleep, no real waiting)
- `sync/tests/test_busy_machine.py`, the real `AgeCipher` with `passphrase.decrypt` replaced: refused twice then opened → the data; refused for ever → `MachineBusy` after 60 s, not
  before; refused, then "Decryption failed" → `CannotOpen` with no further try.
- The same file, real pyrage, no replacement (a hand-made header; 4 ms each): factor 35 gives exactly the text the code looks for (a new pyrage that words it otherwise fails here),
  and `decrypt` raises `CannotOpen` for it without one wait; a wrong key, a cut file and junk → `CannotOpen` without one wait.
- `unseal` with two keys, busy at the first: `MachineBusy`, the second key not tried.
- For the callers, a cipher that is busy only for chosen sealed bytes, so that each test reaches the opening it names (and asserts that it did); for the same outgoing number use other valid bytes,
  since the same bytes are never opened. Sync now keeps no "gói không mở được" / "thiếu chìa khóa" problem, receives nothing, and the next sync receives it all; the page shows the text;
  a waiting bundle whose number already has a file in `PV-Sync` is neither given up nor deleted (today a busy machine would call that file damaged); no opening happens inside a transaction
  while bundles are applied;
  a backup writes no file, the kept problem is `UNEXPECTED`, older backups stay; a restore says the text, never offers to give up bundles, and leaves the live database as it was, also when only an image key of the old database is busy;
  choosing another folder is refused with the text on a page that opens; "Xem bản cũ" shows the text; a picture's page and its API answer show the text, and the next view opens it at once.

Focused checks: `uv run pytest` on `apps/sync/tests/test_busy_machine.py`, `test_keys.py`, `test_backup.py`, `test_pull.py`, `test_restore.py`, `test_image_keys.py`, `apps/media/tests/test_keys.py`,
`test_storage.py`, `backend/tests/test_owner_text.py`, `backend/tests/test_architecture.py`; then `uv run python scripts/check.py --fast`.

## Left out on purpose
A notice of an earlier bundle that stays until the next sync, and a false `CANNOT_APPLY` when two processes sync at once: both are there today and heal by themselves. A second wait on the page that shows
a refusal, and one lock for all image keys: only after a whole minute of refusals. A factor above 22 needs a machine four times faster than this one and 8 GiB for one opening.

## Ask-first items
The new owner text above: approved by the owner, 2026-12-24. Nothing else.

## Done when
Every line of "Tests first" has a test, and the gate passes.
