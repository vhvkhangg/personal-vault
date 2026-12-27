# Plan: five gaps in sync, backup and restore

**Goal**: what a wide review of the whole code found (2026-12-27) and what holds after a check against the code. Everyday use stays as it is; no model, migration, bundle format, dependency or screen changes.
Spec, read first, in `docs/modules/sync.md`: "The newest bundle gone from the folder" (Slice 8), "Restore" (Slice 6, the refusals), the bullet "Credential Manager cannot be read" (The key), "The name" (Turning on from the page), "Changing the folder". Every text word for word from there.
Nothing ask-first is needed. Each part names the real situation it is for.

## Code (`backend/apps/sync`)
1. **A name already used** (the owner types the same name on the laptop while Drive has brought the desktop's bundles and backups but not yet its identity file; the laptop's pruning then deletes the desktop's backups).
   `services/transfer.py`: `used_machine_names(base: Path) -> set[str]`: `claimed_machine_names` of `PV-Sync`, plus the machine of every bundle name there and of every backup name in `PV-Backup`
   (`bundle.parse_bundle_file_name`, `backups.parse_backup_name`; a missing folder gives none, an unreadable one raises `OSError`, as `names()` does today). Used where a name is chosen: `_use_folder` (only for a machine not
   set up yet), `_claimed_in_use` (rename), the choices of `services/folder.py`. `is_settled` keeps asking the identity files alone. A machine that is not settled may keep its own present name.
2. **The newest bundle gone** (a file deleted from the folder before the other machine received it; both machines then differ in silence).
   `services/push.py::_sync_now`: when `receive_own_newer` was complete, before `_push`: `highest_own(session) < N`, with N the larger of `Machine.sequence` and `last_received_sequence(own)` and N > 0 → `declare_give_up(N, asked_at=None)`.
   The session's names must be the ones listed after `_deliver_waiting`. Both branches of `_sync_now` get it, in one place; nothing is declared while a fresh number is due after a restore (`_fresh_state`), which declares by itself, nor while a bundle still waits in `OutgoingBundle`.
   `_push` then does the rest as for any ask. A sync with the file in place writes nothing.
3. **A folder copied before the last picture or sync** (the owner copies the folder, goes on working, then switches both machines to the copy).
   `services/setup.py::_check_move`: `PicturesInOldFolder` no longer asks for `machine.sequence == 0`. New refusal `StaleFolderCopy(SetupError)`: the folder in use can be read and holds this machine's bundle number `machine.sequence`
   (> 0), and the new folder does not. The order of today's refusals stays; the new one comes after `_check_own_folder`, so a wrong folder keeps its own text.
4. **A restore with an older app** (bundle 5 made by a newer app; offered as lost today, and giving it up loses what an update would read).
   `NewerOwnBundle(SyncError)` with the text of the spec, raised for `bundle.NewerSchema` in `_scan_own` and in `deliver_offline_outgoing` (the bundle waiting in the old database, `_is_bundle_of`): never counted as lost or damaged there.
   `_catch_up_candidate` already turns a `SyncError` into the refusal, and nothing is changed. The ordinary pull keeps its problem "app mới hơn".
5. **Windows does not let the key be read.** `adapters.CredentialManagerKeys.get` turns whatever the backend raises into `KeyStoreError` (as `set` does; no text of the original error). `KeySources.stored: str | None`, None = could not be read: `ring_keys` empty,
   `store_ring` writes nothing. `open_secret` goes on to the files. No key known at all and `stored is None`: `KeyStoreUnreadable(SyncError)` with the text of the spec, from `require_keys`, `open_secret`, `_restore_keys` and, before a new key would be made, `_use_folder`.
   Look at every other caller of `adapters.keys.get` and `read_key_sources` (the status page among them): none may raise a raw error or show a key.

Reuse what is there: no second listing of the folder where the session has the names, no new state, no new table.

## Tests first (one line per rule; `laptop.py` and `computers.py` give the second machine)
- Names: only a bundle, only a backup, only an identity file of "desktop" in the folder → `NameTaken` at turning on and at renaming, and never proposed; a folder without `PV-Backup`; an unreadable `PV-Backup` → the folder error;
  the present name of a machine that is not settled stays allowed.
- Newest bundle: the desktop deletes a record for good and edits another, pushes N, the file is removed before the laptop pulls; the next sync of the desktop sends N+1 giving up N; after the laptop's sync both are equal. The laptop
  had received N already: nothing comes back, no conflict, and both machines' next syncs settle with nothing to send. File in place: a sync sends nothing. A bundle that only carried an ask is asked again. After a restore with a fresh number: one declaration, not two.
- Folder: a picture added after the copy, with `sequence` 0 and above 0 → `PicturesInOldFolder`; a picture synced after the copy → `StaleFolderCopy`; an up-to-date copy passes; the old folder gone or unreadable → passes as today; another machine's folder → `NotThisMachineFolder`.
  Nothing is saved by a refusal; the page shows the text.
- Restore: an own bundle of a newer app after the backup, alone, before a readable one and behind a lost one → the refusal on the page and in the command, the database and `PV-Sync` untouched, giving up never offered; the same for the waiting bundle of the old database.
- Key store: `get` raises a backend error: sync, backup, restore and opening a picture work with the key files, and Credential Manager is not written; no key file: the text on the sync page, in a sync and at turning on, and no key file is made. The error's text and the key are in no log.
- `backend/tests/test_owner_text.py` for the new texts.

## Checks to run
`backend/apps/sync/tests` (all, `-n auto`), `backend/apps/media/tests`, `backend/tests/test_architecture.py`, `test_owner_text.py`, and the light `check.py` steps.

## Done when
Every rule above has a test that failed before, no existing test is weakened (one that relied on the picture rule holding only before the first bundle may follow the new rule; say which), nothing else changed. A behaviour the spec leaves open: stop and report.
