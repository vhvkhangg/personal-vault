# Seal with a key pair, not a passphrase

**Goal.** Every sealed file (bundle, identity file, backup, image key, picture) goes through one small module that uses age X25519 key pairs. The passphrase mode (scrypt)
goes, and with it all that only worked around its slowness. **This slice removes code**: the product code and the tests must both end smaller than they are now; if
yours grow, stop and report.

**Read:** `docs/modules/sync.md` → "What a bundle holds", "The key (S5a)" (the whole section), "A backup" steps 2–3; `docs/modules/media.md` → "Storage and encryption";
`.claude/rules/coding-principles.md`, `backend.md`, `testing.md`, `privacy.md`. The commit that added the busy-machine work is `def10d3`.

## Change
- **New `backend/shared/sealing.py`** (moved from `X25519Cipher` in `media/adapters.py`; plain functions, no class, no `Protocol`): `new_identity()`, `is_identity(text)`,
  `seal(data, *, identity)`, `unseal(data, *, identity)`; one `CannotOpen` with no text for a wrong key or a damaged file. `sensitive_variables` as today. It is the only module that imports `pyrage`.
- **`media`**: `KeyCipher`, `X25519Cipher`, `key_cipher` go; `services/keys.py` and `services/pictures.py` call `shared.sealing`. `MediaCannotOpen` stays the error the module
  shows: `_decrypted` catches the shared `CannotOpen`, so that the second copy of a key is still tried. Nothing else
  of the image keys changes (their memory and their one-minute rule stay).
- **`sync/keys.py`**: `KEY` = `pv2-<14 digits>-<age identity>`; one `is_key(text)`: the form **and** `sealing.is_identity` (a checksum that is wrong is no key), used by `keys_in_file`, `ring_lines`
  (any other line is ignored) and wherever `KEY.fullmatch` or `is_generated` decides now; `identity_of(key)`. `make_key` uses `sealing.new_identity()`. `MAX_RING_KEYS = 13` with its reason (2,560 bytes for one
  Windows entry). `key_file_name`: day + first 8 hex digits of the SHA-256 of the key, all 64 when `long`. The new header text (spec). Gone: `is_generated`, `has_generated`, `_sort_key` (plain
  `sorted` gives the order).
- **`sync/adapters.py`**: gone are `Cipher`, `AgeCipher`, `cipher`, `CannotOpen` (use the shared one), `normalized`, `_is_busy_refusal` and every `BUSY_*`, `_TOO_SLOW`, `_WORK_FACTOR`, `MAX_WORK_FACTOR`. `seal(data, key)` and
  `unseal(data, ring)` stay, on `shared.sealing`; a caller that passes something that is no key gets `ValueError` with no key in it from `seal`, and `CannotOpen` from `unseal`. `KEY_ENTRY` keeps its value.
- **`sync/services/secrets.py`**: `store_ring` compares what it wants to write with the raw text in Windows, so a ring with an ignored line is written again without it (only once the machine is set up, as
  now). `open_secret` tries the ring, then the keys of the files, without taking the ring's keys out; the order stays, since a stalled Drive must not hold up a picture kept here.
- **`MachineBusy` goes everywhere**: `sync/errors.py` (put `SyncError` back in `services/secrets.py`), `hooks._guarded(lets_out=…)`, `BackupBusy`, `folder.py`, `timer.py`, `media/services/keys.py` and
  `pictures.py`, and "máy đang bận" in `media.selectors.key_note` (text: `media.md`, walk-through 5). `SyncBusy` (another sync holds the lock) and "another program uses the data" are something else: they stay.
- **What stays from `def10d3`**, because it is right without scrypt too: a bundle is opened before the write transaction; a sealed copy is checked in memory before it is written.
- Comments that explain something with scrypt, "a second", "2 s" or "a minute" are corrected or removed (`push.py`, `apply.py`, `transfer.py`, `folder.py`, `secrets.py`, `media/services/keys.py`). Behaviour of these parts does not change:
  `SeenBundle` keeps its columns (dropping two needs a migration), and the check of the PIN after a picture was read stays (Drive can still be slow).
- No migration. No support for `pv1-` keys, passphrase lines or files sealed with them.

## Tests
- `FakeCipher`, the fixtures `fast_cipher` and `real_cipher`, and `PRODUCTION_CIPHER` go: tests seal with the real thing. A test that needed a cipher that fails, counts or waits patches `adapters.seal` or `adapters.unseal` (or the function of `shared.sealing`).
- Test keys come from one helper in `sync/tests/fakes.py` that builds a valid key for a given minute: an identity of its own **for each minute**, made with
  `sealing.new_identity()` and kept for the process (one identity for all would let every key open every file). **No key text in the repo**, and none in a `parametrize` value or id (pytest-xdist collects in several processes: use names).
- `test_busy_machine.py` goes. Kept, moved to the file of its topic: no file is opened inside a transaction while bundles are applied. The busy case in `test_timer.py` goes; the two texts in `test_image_keys.py` and `test_public_sync.py` follow the spec.
- Write first (in `test_keys.py`, `test_bundle.py`, `shared/tests/test_sealing.py`):
  1. a round trip; a wrong key, an empty, cut or changed file: `CannotOpen`, with no text;
  2. a made key has the form, is accepted, and its file gives it back; one changed letter, a `pv1-` key and a plain sentence are no key, in a key file and in the ring;
  3. a ring with an ignored line and a good key opens with the good key, and turning on or a sync writes the ring without the ignored line;
  4. the file name is exactly the day and the SHA-256 digits; when a damaged file already has the short name, the key is written under the long one;
  5. a sealed file, a key file and the log hold no public key (`age1` and 58 characters), and a sealed file and the log hold no identity;
  6. 13 keys fit in 2,560 bytes of UTF-16 and a 14th does not; with 14 key files the ring keeps the oldest 13 and a file sealed with the 14th still opens from the folder;
  7. (there already: `test_keys.py`, two machines turned on at once; keep it);
  8. an architecture test: only `shared.sealing` imports `pyrage`.
- 1, 2, 6 are partly there (`media/tests/test_storage.py`, `media/tests/test_keys.py`, `sync/tests/test_keys.py`): move and extend, do not write twice.
- Tests of old passphrase lines (`test_keys.py`, `test_setup.py`) go. Tests with a wrong key use another valid key. `vault/tests/test_stale_admin.py` loses its `FakeCipher`.
- `test_folder_lock.py`: watch the picture files written (`MediaFolder.write_new`, not `keys/`), since sealing the image key now goes through the same function.
- Everything else keeps its assertions. The counts that guard the memory of image keys and their one-minute rule stay (`media.md`), and so does `test_closed_meanwhile.py`; a test that only checked
  that something slow is not done twice in `sync` goes.

**Checks** (as your skill says to run them in the copy): pytest `-n auto -q` on `backend/apps/sync backend/apps/media backend/apps/vault/tests/test_stale_admin.py backend/shared backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_outbox_complete.py`, then `scripts/check.py --fast`.
**Approved** (owner, 2026-12-24, `docs/plans/simplify.md` 2): the new format of keys and sealed files, with no support for old ones. No new dependency, no migration.
**Done when** the tests pass, `git grep -i "scrypt\|MachineBusy"` finds nothing under `backend/`, and the diff removes more lines than it adds, in the code and in the tests.
