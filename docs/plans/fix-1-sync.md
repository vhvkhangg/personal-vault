# Plan: five gaps in sync, backup and restore

**Goal**: what a wide review of the whole code found (2026-12-27) and what holds after a check against the code. Everyday use stays as it is; no model, migration, bundle format, dependency or screen changes.
Spec, read first, in `docs/modules/sync.md`: "The newest bundle gone from the folder" (Slice 8), "Restore" (Slice 6, the refusals), the bullet "Credential Manager cannot be read" (The key), "The name" (Turning on from the page), "Changing the folder". Every text word for word from there.
Nothing ask-first is needed. Each part names the real situation it is for.

## Code (`backend/apps/sync`)
1. **A name already used** (the owner types the same name on the laptop while Drive has brought the desktop's bundles and backups but not yet its identity file; the laptop's pruning then deletes the desktop's backups).
   `services/transfer.py`: `used_machine_names(base: Path) -> set[str]`: `claimed_machine_names` of `PV-Sync`, plus the machine of every bundle name there and of every backup name in `PV-Backup`
   (`bundle.parse_bundle_file_name`, `backups.parse_backup_name`; a missing folder gives none, an unreadable one raises `OSError`, as `names()` does today). Used where a name is chosen: `_use_folder` (only for a machine not
   set up yet), `_claimed_in_use` (rename), the choices of `services/folder.py`. `is_settled` keeps asking the identity files alone. A machine that is not settled may keep its own present name.
   The files may also arrive between choosing the name and the first use. `_claim_name`, shared by sync and backup: no identity file under the name, this machine never used the folder (`sequence` 0, nothing of its own received,
   `last_backup_at` empty) and the name is used there → `SameMachineName`, before anything is claimed, received or pruned. A machine that did use the folder writes its identity file again, as today.
2. **The newest bundles gone** (files deleted from the folder before the other machine received them; both machines then differ in silence).
   `services/push.py::_push` works out one `declare_from`: with H = `highest_own(session)` and N = the larger of `Machine.sequence` and `last_received_sequence(own)`: H < N → H + 1; else today's `known + 1` when `fresh`; else none.
   It goes to `recovery_push` and is stored by `declare_give_up` in the guarded transaction, where `fresh` is stored today; the number of the new bundle is chosen as today. So earlier declarations, asks and send-backs travel again by the rules that exist.
   Only when this machine's identity file was in the folder as the sync found it (`open_session` before `_claim_name` writes one): a folder without it is one that Drive has not filled yet; the next sync looks again. A sync with the files in place writes nothing.
3. **A folder copied before the last picture or sync** (the owner copies the folder, goes on working, then switches both machines to the copy).
   `services/setup.py::_check_move`, while the folder in use can be read: `PicturesInOldFolder` for a picture whose change is not sent **or is in the bundle that still waits** (`SyncChange.bundle` = the number in `OutgoingBundle`), whatever `machine.sequence` is.
   New refusal `StaleFolderCopy(SetupError)`: the highest bundle of this machine in the folder in use is higher than the highest in the new one (the files are compared, not `machine.sequence`: a restored machine has newer ones).
   The order of today's refusals stays; the new one comes after `_check_own_folder`, so a wrong folder keeps its own text.
4. **A restore with an older app** (bundle 5 made by a newer app; offered as lost today, and giving it up loses what an update would read).
   `NewerOwnBundle(SyncError)` with the text of the spec, raised for `bundle.NewerSchema` in `_scan_own` and in `deliver_offline_outgoing` (the bundle waiting in the old database, `_is_bundle_of`): never counted as lost or damaged there.
   `bundle.read_bundle`: our `format` with an integer `version` above `VERSION` raises `NewerSchema` too, before the shape is checked; a lower one or another format stays `UnknownBundleFormat`. The ordinary pull so says "app mới hơn" for both.
   `_catch_up_candidate` already turns a `SyncError` into the refusal, and nothing is changed.
5. **Windows does not let the key be read.** `adapters.CredentialManagerKeys.get` turns whatever the backend raises into `KeyStoreError` (as `set` does; no text of the original error). `KeySources.stored: str | None`, None = could not be read: `ring_keys` empty,
   `store_ring` writes nothing. `open_secret` goes on to the files. No key known at all and `stored is None`: `KeyStoreUnreadable(SyncError)` with the text of the spec, from `require_keys`, `open_secret`, `_restore_keys` and, before a new key would be made, `_use_folder`.
   Its text reaches the owner everywhere: as a `BackupError` from backup and restore (a kept `BackupProblem`: `KEYS`), in the problems of a sync (`_OWN_PROBLEMS`; the kind that fits best, no new one), as what is wrong with a picture (`picture_problem`).
   Look at every other caller of `adapters.keys.get` and `read_key_sources` (the status page among them): none may raise a raw error or show a key.

Reuse what is there: no second listing of the folder where the session has the names, no new state, no new table.

## Tests first (one line per rule; `laptop.py` and `computers.py` give the second machine)
- Names: only a bundle, only a backup, only an identity file of "desktop" in the folder → `NameTaken` at turning on and at renaming, and never proposed; a folder without `PV-Backup`; an unreadable `PV-Backup` → the folder error;
  the present name of a machine that is not settled stays allowed.
  Bundles or backups of the name arrive after turning on, before the first sync, and before the first backup → refused, no identity file written, nothing received or deleted; a machine that used the folder gets its identity file back.
- Newest bundles: the desktop deletes a record for good and edits another, pushes N, the file is removed before the laptop pulls; the desktop's next sync sends N+1 giving up N; after the laptop's sync both are equal. The last two files gone: given up from the lower one.
  Both machines lose their last two at once, each with other edits: after a few rounds both are equal, no gap, no open `GiveUp`, and one more round sends nothing. The laptop had received N already: no false conflict, one send-back may travel, then both settle.
  A lost bundle that held only an ask, or only a send-back: it travels again. The old file comes back late: nothing changes. File in place: a sync sends nothing. A bundle still waiting is delivered byte for byte, not given up. No identity file in the folder: nothing is declared at that sync.
  A backup made by hand after N was delivered, N removed, that backup restored: the first push declares from N, not from N+1; the cases with a waiting row stay as they are.
- Folder: a picture added after the copy, with `sequence` 0 and above 0, and one in a bundle whose delivery failed → `PicturesInOldFolder`, then after a delivery and a new copy it passes; a picture synced after the copy, and own bundles above the restored number → `StaleFolderCopy`;
  an up-to-date copy passes; the old folder gone or unreadable → passes as today; another machine's folder → `NotThisMachineFolder`. Nothing is saved by a refusal; the page shows the text.
- Restore: an own bundle of a newer app after the backup, alone, before a readable one and behind a lost one → the refusal on the page and in the command, the database and `PV-Sync` untouched, giving up never offered nor possible from the command; the same for the waiting bundle of the old database; each with a newer migration and with a newer format version.
- Key store: `get` raises a backend error: sync, backup, restore and opening a picture work with the key files, and Credential Manager is not written; no key file: the text on the sync page, in a sync and at turning on, and no key file is made. The timer's sync on a day that already has a backup shows it too; once Windows lets the key be read, the next sync clears it. The error's text and the key are in no log.
- `backend/tests/test_owner_text.py` for the new texts.

## Checks to run
`backend/apps/sync/tests` (all, `-n auto`), `backend/apps/media/tests`, `backend/tests/test_architecture.py`, `test_owner_text.py`, and the light `check.py` steps.

## Done when
Every rule above has a test that failed before, no existing test is weakened (one that relied on the picture rule holding only before the first bundle or that a newer format version is an unknown format may follow the new rule; say which), nothing else changed. A behaviour the spec leaves open: stop and report.
