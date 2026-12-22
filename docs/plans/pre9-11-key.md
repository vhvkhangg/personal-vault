# pre9-11: the app makes the key; no passphrase (S5a of `sync-safety.md`)

**Goal**: the owner never types or keeps a passphrase. The app makes a key, keeps each key in its own file in
the sync base folder and a copy in Windows Credential Manager, joins a second machine from those files, and
never loses a key. Sealing does not change.

**Read**: `docs/modules/sync.md` → "The key and turning sync on" → "What the owner gets", "The key (S5a)"
(every rule and text of this plan) and, from "Turning on from the page (S5b)", only the bullet "The name";
Slice 2 "Use cases" (the identity check that stays).
**Approved** (owner, 2026-12-21): the design in `sync-safety.md` → "The key", format changes, a labels-only
migration. No new dependency (`secrets`, `base64`, `ctypes` are standard library).

## 1. The ring is the secret (`adapters.py`, new pure module `apps/sync/keys.py`)
- `keys.py` (no Django): `KEY` regex `pv1-[0-9]{14}-[A-Z2-7]{52}`; `make_key(now)` (32 random bytes, base32,
  no padding); `ordered(keys)` (by the time inside, a line that is not a generated key first, then text, no
  duplicates); `keys_in_file(text)` (generated keys on lines "Chìa khóa: <key>", every other line ignored);
  `key_file_name(key, *, long)` (`PV-Chia-khoa-<yyyymmdd>-<first 8 random chars>.txt`; `long`: the whole random part); `key_file_text(key)` (the
  spec's fixed text, then "Chìa khóa: <key>"); `ring_text(keys)` / `ring_lines(text)` (one key per line,
  kept exactly as stored).
- The `secret: str` passed everywhere today becomes the ring text. `adapters.unseal` tries each line in turn
  and raises `CannotOpen` only when none opens. `adapters.seal` seals with the line it is given; callers pass
  the sealing key (below). A single-line ring (every test's secret) behaves as today.
- Key files in the base folder (`settings.SYNC_DIR`; S5b changes where it comes from): `key_file_texts(base)`
  (every readable `PV-Chia-khoa*.txt`), `write_key_file(base, name, text)` (`write_new_file`, never replaces; a name taken by another key → the long name).

## 2. One service for the keys (`services/secrets.py`, then every reader)
- `known_keys() -> Keys | None` (frozen: `ring` text, `sealing` key or None), reads only: union of
  `adapters.keys.get()` and the keys in the files, `ordered`; `sealing` = the oldest generated key that has a
  readable file, else the first line when the folder is not set (tests). Used by turn-on and the status.
- `load_keys() -> Keys | None` = `known_keys()` plus repairs, only when a Machine exists: the ring rewritten
  when it differs (only keys that have a file, at most the 15 oldest; a failed write logged without the key);
  the file of any generated ring key that no file holds written and read back (a ring line that is not a
  generated key is never published). Sealing with no sealing key → the folder error, nothing sealed; opening
  uses the ring as it is. A folder that cannot be read: the ring as it is.
- Every place that reads `adapters.keys.get()` uses `load_keys` instead (`transfer.open_session` and line
  ~431, `backup.py` ~129 and ~341, `apply.py` ~920, `secrets.py`): sealing calls get `sealing`, opening gets
  `ring`. `selectors.py` ~142 (status) reads only (`adapters` level, no service import, import contracts
  unchanged). Media keeps calling `seal_secret` / `open_secret`; its failure throttle stays as it is.

## 3. Turning on (`services/setup.py`, `sync_setup`)
- `turn_on(*, name: str | None, now) -> Machine`: no `SYNC_DIR` → `NoSyncFolder`. Keys known → use them. None
  and no file under `PV-Sync`, `PV-Backup`, `PV-Media` → `make_key`, write its file and read it back. None
  but data there → `KeyNotFoundYet` (the spec text), nothing saved. Then `check_folder_passphrase(ring)`:
  CANNOT_OPEN → the other-machine text, UNREADABLE → the wait text, nothing saved. Then the Machine (an
  existing one is kept with its name; else the given name checked by today's rules, else the proposed one),
  then the ring. The identity file is claimed at the first sync, as today.
- The proposed name: `laptop` when `adapters.power.has_battery()` (ctypes `GetSystemPowerStatus`:
  `BatteryFlag` 128 or 255 → no battery), else `desktop`, + `-` + the first 6 hex of the machine id (create
  the Machine with that id); a name whose identity file is already in `PV-Sync` takes 8, then 10 hex. A
  fake in tests. Nothing is written (key file, Machine, ring) before every check above passed.
- `sync_setup`: no prompt, `--name` optional, calls `turn_on`, prints "Đã bật đồng bộ cho máy “{tên}”."
  Remove `check_passphrase`, `set_passphrase`, `PASSPHRASE_MIN_LENGTH`, `PassphraseTooShort`, `--passphrase-only`.

## 4. Texts
- `NotSetUp`, `PassphraseChanged`, `OtherMachinePassphrase`, the matching `ProblemKind` and `BackupProblem`
  labels, `selectors.PROBLEM_MESSAGES` (the unreadable bundle), `media/errors.py`, `bundle.py` and restore
  errors, the admin status line ("Chìa khóa: có ở máy này" / "chưa có"): the spec's texts; stored enum values
  stay (labels-only migration). The refused-restore text for own bundles it cannot open gets the spec's
  extra sentence. `test_owner_text` fails on any owner text with "passphrase" or "sync_setup".

## Tests first (one line per rule)
- `make_key` format, two calls differ; `ordered`; `keys_in_file` ignores malformed and other lines; a key
  file name taken by another key gives the long name;
  `key_file_name` / `key_file_text` hold the spec's text; a ring line with spaces is kept exactly.
- Ring: a file sealed with either of two keys opens; none → `CannotOpen` (once with the real age cipher).
- `load_keys`: ring only → its key file written, never replaced; file only → ring set; both differ → union,
  sealing = the older with a file; a Drive clash copy is read; a file the app wrote is never rewritten; a key
  file that cannot be written → nothing sealed (push, backup, image key refused with the folder problem).
- `turn_on`: first machine makes one key and its file; a second machine takes the file's key and makes none;
  data but no key file (each of the three folders) → refused, nothing saved; keys that do not open the
  other identity → refused; unreadable → wait text; run twice → same machine, name and key.
- Two machines turned on before Drive caught up: after both sync, both rings hold both keys, both seal with
  the older, each opens the other's bundles, backups and image keys; no key is ever lost.
- Name: battery fake → `laptop-xxxxxx`, none → `desktop-xxxxxx`; a claimed name → 8 hex; `--name` honoured.
- A refused turn-on writes nothing anywhere (no key file in a wrong folder); a ring with an old passphrase
  line never gets a key file for it; the ring keeps at most 15 keys and the rest still open from the files.
- The key never appears in logs (caplog), command output, the admin page or an error; owner texts as above.
  Existing passphrase tests become key tests.

**Checks**: `uv run pytest -n 4 backend/apps/sync backend/apps/media backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_migrations.py`,
then `scripts/check.py --fast`. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** set-up needs no passphrase, a second machine joins from the key files alone, and no path loses a key.
