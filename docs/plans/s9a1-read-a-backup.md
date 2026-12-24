# S9a, job 1 — Reading a backup as plain data

Goal: `services.open_backup(...)` gives every synced record of one of this machine's backups as plain data, without a file on the disk and without
the live database being touched. No page yet (job 2). Spec: `docs/modules/sync.md` → "Looking into a backup (S9a": the parts "Opening a
backup", its table of texts, and "Privacy". Design: `docs/plans/s9-old-version.md` → "Reading a backup". Approved by the owner
2026-12-24. No migration, dependency, sync format or privacy rule changes.

## Code (all under `backend/`)
1. **One JSON form.** Move `encode` from `apps/sync/bundle.py` to new `shared/plain_json.py` (pure; both use it from there).
2. **Every record.** `apps/vault/internal.py`: `every_record(shapes) -> Iterator[tuple[str, UUID, dict]]`, the same dicts as `record_of` for
   every entry and every other synced model with a `rev`, with one query per table (group module rows and child rows by entry; child
   rows in `pk` order as `_entry_record` has them). `apps/sync/records.py`: `every_record()` wraps it.
3. **Newer app.** One function used by `services/backup.py` `_check_schema` and by the child: any applied migration, of any app, that is not in
   `MigrationLoader(None).disk_migrations` means a newer app. Today `_check_schema` skips apps it does not know at all, so a wholly new app gets
   through. The test database holds migrations of `canarytest`, which children with other settings do not know: a small helper in
   `apps/sync/tests/` removes those `django_migrations` rows (and puts nothing else right) for the tests that need it, also in
   `test_restore_process.py`. The check itself gets no exception for tests.
4. **Settings of the child.** `config/settings/backup_copy.py`: `base` plus `BACKUP_COPY = True`, database `:memory:` with
   `PRAGMA temp_store=MEMORY` and no WAL, a random `SECRET_KEY`, `DATA_DIR`/`REAL_DATA_DIR` a path that does not exist, logging to
   nowhere. It must not import `config.env` (that reads `.env` and knows the owner's folders).
5. **The child.** Command `apps/sync/management/commands/read_backup_copy.py`, thin, `requires_system_checks = []`, help in Vietnamese (says that only the
   app itself uses it); the work in new `apps/sync/backup_copy.py`. Refuses unless `getattr(settings, "BACKUP_COPY", False)`. Reads stdin
   (bytes) → `connection.connection.deserialize(...)` → `PRAGMA integrity_check` → newer app → owner (the one row of `sync_machine`: name,
   machine_id) → the ids in each synced table that is there → `migrate` (verbosity 0) → `every_record()` without the rows whose table was there before and lacked their
   id → one JSON object on stdout: `{"problem": "damaged" | "newer"}` or `{"machine": [name, id], "records": [[entity, id, record], …]}`. Nothing else on stdout. Any other
   failure: exit code 1, and nothing of the error is printed.
6. **Starting it.** `apps/sync/adapters.py`: `Protocol` `BackupReader.read(data: bytes) -> bytes` and `ChildProcessReader`, module variable
   `backup_reader`. `subprocess.run([sys.executable, manage.py, "read_backup_copy"], input=…, stdout=PIPE, stderr=DEVNULL, timeout=120)`, no shell, no new
   window. The environment is a new dict: only what Windows and Python need from ours (`SYSTEMROOT`, `TEMP`, `TMP`), plus `DJANGO_SETTINGS_MODULE`,
   `PYTHONUTF8=1`, `PYTHON_KEYRING_BACKEND=keyring.backends.null.Keyring`. A time-out or another exit code: one own exception without the output in it.
7. **Opening.** New `apps/sync/services/open_backup.py`, exported by `services/__init__.py`:
   - `own_backups(*, mode) -> list[BackupFile]`: this machine's, newest first; of two made in one minute only the newer.
   - `open_backup(at: str, *, mode, now) -> OpenBackup`; `at` is the stamp of the file's name (`20261220-081532`). `OpenBackup`: `name`, `local_time`,
     `records: dict[tuple[str, UUID], dict]` with `repr=False`.
   - Both raise `NeedsPin` unless `mode is PrivacyMode.PRIVATE`, before anything else.
   - Order: the slot (below); `using_folder()` until the end; machine; keys (`_backup_keys().ring`); `_file`, read, `_opened`; `adapters.backup_reader.read`;
     check the shape of the answer and that the machine is exactly ours (name and id). Reuse the helpers of `backup.py`; none is copied.
   - **The slot**: one module-level holder for the last opened backup, key (folder, machine id, file name). A hit is used only within 10 minutes of its last use
     (`now` given by the caller; a clock set back counts as expired). A daemon `threading.Timer` empties it 10 minutes after the last use. One
     opening at a time: `lock.acquire(timeout=30)`, then the "being opened" text; who waited looks at the slot again first.
   - Errors: subclasses of `BackupError`, one per line of the spec's table, its text word for word. A file that is gone is "cleared meanwhile", any other
     `OSError` on it is the folder text. `now`, mode and names are not logged; a failure logs its type only.
   - `sensitive_variables()` wherever a secret, the file's bytes or records are local.
8. **Lists to extend, with a short reason each**: `pyproject.toml` import contracts (`sync.backup_copy` may use `sync.records`), `test_architecture.py` (names
   of `vault.internal` that `sync.records` may use), `test_outbox_complete.py` (`own_backups` and `open_backup` write nothing).

## Tests first (`apps/sync/tests/`, synthetic data)
- `test_backup_copy.py`: `every_record()` equals `record_of` for each record of a vault with a story (names, tags, picture, credit), a film with episodes, an account with
  follow decisions, a ledger entry, a trashed and an NSFW entry; its number of queries does not grow with the number of entries. Newer app: a migration of a known app and of an unknown app; the
  existing restore refuses both too.
- `test_open_backup.py`, with a fake reader: each line of the table of texts; both functions refuse PUBLIC before the reader or the folder is touched; a second opening within 10 minutes does not
  read again, after 10 minutes, for another backup, folder or machine it does; the timer empties the slot; a hit still works when the file was cleared; two requests at once read once; the folder cannot be changed and
  the app cannot be left (`changing_folder` → `SyncBusy`) meanwhile, a backup can be made; a wrong shape, another machine's name or id; no value in `repr`, log or error.
- `test_open_backup_process.py`, the real child (as `test_restore_process.py`): a backup of a real sealed file gives the same records as here, Vietnamese text, amounts and times
  included; the live database file and the data dir are the same before and after, byte for byte and name for name; an older copy (one `sync` migration back) is read; a damaged one, a newer
  one; a record that a migration adds is not in the answer; the child refuses other settings; its environment holds no `PV_` name; a child that never ends is killed at the time limit (a
  short one in the test) and leaves no process.

Focused checks: `uv run pytest` on these files, `test_restore*.py`, `test_bundle.py`, `backend/tests/test_architecture.py`, `backend/tests/test_outbox_complete.py`, `backend/tests/test_settings.py`,
`backend/tests/test_owner_text.py`; `uv run python scripts/check.py --fast`. Measure once with 10 000 synthetic entries and report: seconds to open, and memory of the slot.

## Done when
Every line above has a test, the gate passes, and nothing in the app calls `open_backup` yet.
