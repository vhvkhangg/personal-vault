# Sync and backup (`sync`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Design and why:
[sync-backup.md](../sync-backup.md). Phase 5 builds this module in slices
([roadmap.md](../roadmap.md) → Phase 5), one section each: the outbox (1), the bundle
format and keys (2), push and pull (3), apply and conflicts (4), backup and restore (5),
the real run between the two machines (6).

## Purpose
Two machines that are never online together hold the same data. Each records every
change it makes, exchanges encrypted change files through the Google Drive for desktop
folder, applies the other's changes, and asks the owner when both changed the same thing.

## Slice 1 — The outbox

### What the owner gets
Nothing changes in daily use. From now on every write is recorded as a change waiting to
be sent ("Hộp thư đi"), and the records made before today are recorded once, so the first
sync (slice 3) carries everything. Admin shows the waiting changes read-only: what kind
of record, its id, created / changed / deleted, when, and whether it was sent. No titles:
ids only.

### The sync unit: what one change carries
A change names one **record**; slice 3 sends the record's full state after the change.
| Record (entity) | What it includes | Its `rev` |
|:---|:---|:---|
| An entry (`vault.entry`, any kind) | The entry, its module row (story, film, person, account…), names, tag links, episodes, follow decisions, and the links it holds in a column (`Account.holder`, `Film.adapted_from`) | `Entry.rev` (exists) |
| A relationship (`people.relationship`) | The link row | new `rev` |
| A credit (`people.credit`) | The link row | new `rev` |
| A tag group, a tag (`vault.taggroup`, `vault.tag`) | The row | new `rev` |
| A platform (`people.platform`) | The row | new `rev` |
| A reference row (`vault.country`, `vault.language`, `vault.currency`) | The owner's edits: names, "thường dùng" | new `rev` |

- **Links get their own `rev`** (a change from Phase 4, owner 2026-11-30): a relationship or
  credit write no longer gives both people (or the work) a new rev. Otherwise adding a
  credit on one machine and editing the person on the other would look like a conflict on
  the person, although they changed different things. `vault.bump_rev` goes away.
- **Child rows** (names, tag links, episodes, decisions) have no rev: they travel with
  their entry, and every child write already stamps the entry (`save_with_stamp`).
- **Not synced:** the login account, PIN and lock state (each machine has its own, owner
  2026-11-30); sessions; the outbox itself; the search and name indexes (rebuilt from the
  records on the receiving side).

### Model (in `vault`)
| Model | Fields | Notes |
|:---|:---|:---|
| `SyncChange` (Hộp thư đi) | `id` (UUIDv7: the order), `entity` (text: the record type above), `entity_id` (UUID), `base_rev` (UUID, null = a new record), `rev` (UUID), `operation` (`upsert` / `tombstone`), `created_at`, `sent_at` (null until slice 3) | Ids and revs only, no content; never edited except `sent_at` |

It lives in `vault`, the write path every module already uses, so recording a change needs
no new dependency (`sync` reads it in slice 3 through the internal read scope, as indexing
does). Several changes to one record before a push stay separate rows; the push sends the
record once, from the first change's `base_rev` to the last change's `rev`.

### Use cases (services)
One recorder in `vault.services` (Pattern: Unit of Work, inside the caller's transaction):
- Entries: `create_entry` records `upsert` with `base_rev` empty; `save_with_stamp`
  records `upsert` from the old rev to the new one. Every entry write already goes
  through one of the two, so modules change nowhere for entries.
- Other records: `insert_record(row)`, `save_record(row, fields=…)` and
  `delete_record(row)` give the row a new rev (or a tombstone), save or delete it and
  record the change; the tag, platform, relationship, credit and reference services call
  them instead of `save()` and `delete()`. A save that changes nothing records nothing.
- Deletes: `record_tombstone(entity, id, base_rev)` before the row goes:
  `purge_entry`, `empty_trash` (one tombstone per entry: it collects the ids first),
  `delete_tag`, `delete_group`, `remove_relationship`, `remove_credit`. Rows that go with
  them by cascade (an entry's children and links, a tag's links) get no tombstone of
  their own: the receiving machine deletes them the same way.
- Trash and restore are ordinary changes (`deleted_at`), not tombstones.

### The first changes (a data migration, owner approved)
- Every existing entry gets one `upsert` change (`base_rev` empty, its current `rev`).
- Records that get a `rev` now: rows the owner made (tags and groups not in the seed,
  added platforms, relationships, credits) get a new random rev and one `upsert` change.
- **Seeded rows** (the fixed-id tags, groups and platforms, and the reference rows from
  `reference_data.json`) are the same on both machines: they get one fixed rev, the
  same everywhere, and no change. An owner's edit of a seeded row after today syncs
  normally; one made before today is not carried (owner 2026-11-30).
- Reversible: going back removes the changes and the new `rev` columns.

### Privacy
- A change holds ids, revs and the record type, never a title or any field value; it is
  written in the same transaction as the record, whatever the mode.
- No endpoint lists changes. Admin (PRIVATE mode only) shows them read-only; a change of
  a PRIVATE record is shown there like any other, as admin shows PRIVATE records.
- Logs: ids only, as everywhere.

### Tests (written first)
- **Outbox completeness** (the safety net, a test that grows with every module): a
  scripted run calls every write service of every module once; after each call, every
  row added, changed or deleted in a synced table must be covered by a change of the
  right record (an entry's child row by its entry). A new service that forgets the
  recorder fails it. Paired with a check that every synced model is in the record table
  above, so a new model cannot be left out unnoticed.
- `base_rev` / `rev` chains: create, two edits, trash, restore, purge give one chain with
  no gap; an empty change writes nothing and records nothing.
- Links: a credit or relationship write records the link, not its ends; the ends' revs do
  not move.
- `empty_trash`: one tombstone per entry.
- The data migration: forward (one change per entry and per owner-made row; seeded rows
  with the fixed rev, no change) and back.
- Admin list read-only, PRIVATE mode only.

### Deferred
- Machine name and the bundle format (slice 2); sending, `sent_at` and pruning sent
  changes (slice 3); applying and conflicts (slice 4).

Decisions (owner, 2026-11-30): the outbox in `vault`, ids and revs only; one change per
write in the writer's transaction; links (relationships, credits) get their own rev and no
longer move their ends' revs; the login account, PIN and lock are not synced; seeded rows
share one fixed rev and pre-sync edits of them are not carried; a reversible data
migration gives existing rows a rev and records one change per existing record; admin
lists the changes read-only.

## Slice 2 — The bundle format and the keys

### What the owner gets
On each machine, once: `manage.py sync_setup` asks for the machine's name and the shared
passphrase (typed twice, never shown), and keeps the passphrase in Windows Credential
Manager. Admin shows this machine's name, whether the passphrase is set, and how many
changes wait. Nothing is sent yet (slice 3); this slice makes the file that will be.

### The `sync` app
- A new app with the label `sync` (approved in ADR-0001). A cross-cutting app: it imports
  `vault` (and reads every row through `vault.internal`, as indexing does: trash,
  tombstones, PRIVATE), never a feature app.
- `Machine` (not synced): one row, this machine's `name` (`[a-z0-9-]`, 1–20, e.g.
  `desktop`, `laptop`) and the last bundle `sequence` (slice 3). The two machines must
  have different names (slice 3 checks the folder).
- The passphrase is never in the database, `.env`, settings or a log: only in Windows
  Credential Manager (`keyring`, entry "sync-passphrase" under `SYNC_KEY_SERVICE`:
  "PersonalVault" only in `prod`, "PersonalVault-dev" for development and a harmless
  default elsewhere, so development
  never reads or overwrites the real one), behind a small `KeyStore` adapter (Pattern:
  Adapter) that tests replace with a fake; test settings make any real use fail loudly.
  It is NFC-normalised wherever it is used, so composed or decomposed Vietnamese accents
  (Unikey settings on the two machines) give the same key.

### What a bundle holds (format version 1)
A bundle is one file, `<machine>-<sequence>.age` with the sequence in 6 digits
(`desktop-000042.age`, so a sort by name is the order; slice 3 writes it), made of:
`age passphrase encryption (scrypt)` of `gzip` of UTF-8 JSON:

```json
{"format": "pv-sync", "version": 1, "machine": "desktop", "sequence": 42,
 "created_at": "2026-12-01T09:00:00Z", "schema": {"vault": "0015", "people": "0008"},
 "changes": [{"entity": "vault.entry", "id": "…", "base_rev": "…", "rev": "…",
              "operation": "upsert", "record": {…}}]}
```

- One item per record changed since the last push: the record's **full state now**, from
  the first unsent change's `base_rev` to its current `rev` (several changes to one
  record travel once). A tombstone carries no record.
- `schema`: each app's latest applied migration; a machine reads a bundle only when its
  own database has applied all of them (the same source on both sides: new code not yet
  migrated is not enough), else "update the app first".
- A record that existed before the outbox (slice 1's first changes) has no base rev: the
  second machine starts empty and receives it as new (slice 3, assumption: it is not set
  up as a copy of the first).
- An entry's record: its `Entry` fields, its kind's module row (story, film, person,
  account…), and its children (names, tag links, episodes, follow decisions). Another
  record: its fields. Values: ids as text, dates and times as ISO 8601 in UTC, links as
  the id of the row they name, never a name.
- Who serialises what: `vault.internal` (the one read scope that sees every row) reads
  every column of every synced model by the record table's rules (slice 1): an entry's
  row, its kind's module row and the rows that link to it without a `rev`; any other
  model with a `rev` as its own record. No module registers anything and none can forget
  a column; a module added later travels with no code, and a test fails if a model fits
  no rule. Models are reached through Django's app registry: no feature app is imported.
- Who may hold what it reads: only `sync.records` imports that read scope, and only the
  push and pull (slice 3) may import `sync.records` or `sync.bundle` (which opens the
  other machine's records), by import-linter allow-lists, so no admin page, endpoint or
  other app can show a record from them.

### Use cases
- `sync_setup` (command): the machine name (asked once; changing it later is refused
  once a bundle was sent, slice 3) and the passphrase, typed twice, at least 12
  characters (owner, 2026-12-01); `--passphrase-only` to type it again on this machine.
- `make_bundle(changes, *, machine, sequence) -> bytes` and `read_bundle(data) -> Bundle`
  (format, version and schema checked; a wrong passphrase or a damaged file is one
  fixed error, never a partial read). In memory only: no plain file is ever written.

### Privacy
- A bundle holds every record, PRIVATE ones and the trash included (full two-way sync,
  brief §5): it is only ever written encrypted, and only into the sync folder.
- The file name carries the machine name and a number, nothing else.
- The passphrase is typed with `getpass` (no echo, not in the shell history), kept only
  in Credential Manager, and never logged or shown; errors never contain it or any
  record value.
- Records are read through `vault.internal` (every row), never through `api`, `admin`
  or the PUBLIC/PRIVATE selectors; only `sync.records` may read it and only the push may
  read `sync.records`; `sync` exposes no endpoint in this slice. The secret and the plain
  text are marked `sensitive_variables`, so an error report never shows them (Django
  honours that only with DEBUG off, as in real use; development data is synthetic).

### Tests (written first)
- Round trip: every synced model (the record table of slice 1) of a populated database
  → bundle → read back → the same values; every field of every synced model appears in
  its record (a forgotten field fails), and a new synced model without a serialiser fails.
- A wrong passphrase, a damaged file, an unknown format or version, a newer schema:
  one fixed error each, nothing applied.
- No plain text: the bundle bytes contain no record value (the canary marker) and start
  with the age header.
- `sync_setup`: name rules, passphrase typed twice and at least 12 characters, stored
  through the `KeyStore` fake, never printed.
- Architecture: `sync` imports no feature app; only `sync` and indexing read
  `vault.internal`.

### Deferred
- For slice 3: the push and pull functions get their own `@sensitive_variables()` and
  are added by name to both import allow-lists (never by loosening them).
- Writing and reading the Drive folder, the sequence, checking both machines use the same
  passphrase (slice 3); applying (slice 4); backups (slice 5).

Decisions (owner, 2026-12-01): `pyrage` and `keyring` added; the `sync` app created; a
passphrase of at least 12 characters, kept only in Windows Credential Manager; machine
names such as `desktop` and `laptop`; bundle format version 1 as above (age of gzip of
JSON, the full state of each changed record); the file name is the machine and the
sequence only, no date or time (Drive keeps each file's time, the bundle its own).

## Slice 3 — Push and pull through the Drive folder

### What the owner gets
A "Đồng bộ ngay" button in admin (and `manage.py sync_now`): this machine writes its
waiting changes as one bundle into the Google Drive for desktop folder, and reads the
bundles the other machine left there, checking each one opens and fits this app. Admin
shows, per machine, how many bundles arrived and wait to be applied (slice 4 applies
them), what this machine last sent, and any problem in plain words ("the other machine
uses another passphrase", "waiting for laptop's bundle 12"). Nothing is applied yet.

### The folder
- `PV_SYNC_DIR` in `.env`: the folder inside Google Drive for desktop (for example
  `G:\My Drive\PersonalVault`); the app uses `PV-Sync\` in it and creates it if missing.
  Not set: the button says so and does nothing. Development uses its
  own folder under the dev data dir unless `PV_DEV_SYNC_DIR` is set; tests a temp dir.
  The app never deletes, renames or rewrites a bundle there.
- Files the app reads: `<machine>-<6-digit sequence>.age` and `<machine>.machine.age`.
  Any other name is ignored, never opened.
- `<machine>.machine.age`: this machine's random id, sealed with the passphrase. Written
  at the first push. Reading the other machine's proves both use the same passphrase;
  finding this machine's own name with another id means two machines took the same name,
  and sync stops with that message.

### Push
In one call (Pattern: Unit of Work around the database part):
1. Read the unsent changes and their records in one transaction (`sync.records`).
   Nothing waiting: nothing written.
2. Number N = one more than the highest of this machine's sequence and its own files in
   the folder (a file written before a crash is never overwritten).
3. Seal the bundle and write it as a temporary file in `PV-Sync\`, then rename it to
   `<machine>-<N>.age`; the rename refuses an existing name, so Drive never uploads half
   a file and no bundle is ever replaced.
4. Mark those changes sent and store N, in one transaction. A crash between 3 and 4
   leaves the changes unsent: the next push sends them again in N+1, and the other
   machine skips what it already has (same rev, slice 4).

### Pull
For the other machine's files, in sequence order:
- A bundle already received is skipped (no duplicate, whatever the order Drive delivers).
- A missing number stops that machine's pull at the gap, shown as "waiting for N"
  (Drive may still be uploading it); later numbers wait.
- Each new bundle is opened and checked (passphrase, format, shape, schema). A good one
  is recorded as received; a bad one stops that machine's pull at it, with the fixed
  message. Received bundles keep no content in the database: slice 4 opens the file
  again to apply it.

### Model (in `sync`, not synced)
| Model | Fields | Notes |
|:---|:---|:---|
| `Machine` (slice 2) | + `machine_id` (UUID, random once), `last_push_at` | This machine |
| `ReceivedBundle` | `machine` (text), `sequence` (int), `received_at`, `applied_at` (null until slice 4) | Unique (machine, sequence) |
| `SyncProblem` | `machine`, `kind` (gap, unreadable, unknown format, other passphrase, newer app, same name, folder), `sequence`, `seen_at` | The latest per machine; cleared when it is gone |

### Use cases
- `push(*, now)`, `pull(*, now)`, `sync_now(*, now)` (push then pull) in `sync.services`;
  the command and the admin button call `sync_now`. Each needs `sync_setup` done (name
  and passphrase) and the folder set; otherwise one fixed message.
- They run in PRIVATE mode only (admin is PRIVATE-only; the command is the owner's).
- When automatic sync runs (at start and every 15 minutes): with slice 4, once applying
  exists.

### Privacy
- The folder holds only sealed files; file names carry the machine name and a number.
- Push and pull are the only code allowed to import `sync.records` and `sync.bundle`
  (added by name to both import allow-lists) and carry `@sensitive_variables()`.
- No record content is stored on receipt, logged or shown: admin shows machine names,
  numbers, times, counts and the fixed messages only.
- The folder paths come from `.env`/settings; Claude never reads or writes the real
  Drive folder (as for the real data dir); development and tests use their own.

### Tests (written first)
- Push: nothing waiting writes nothing; numbers follow on; a leftover file from a crash
  is not overwritten and the changes go again; changes marked sent only after the file
  is in place; the file opens back to the same items.
- Pull: in order; a gap stops and is reported, then continues once the file appears; a
  duplicate or an already-received bundle is skipped; an unreadable file, another
  passphrase, a newer app and a stranger's file name each stop or are ignored with the
  right message; two machines with the same name are refused.
- Two machines in one test: two databases are out of reach in one process, so the test
  plays "laptop" by writing its bundles with the bundle functions (a machine name and a
  passphrase), then pulls them on "desktop".
- Admin button and command through the services; PUBLIC mode never reaches them.

### Deferred
- Applying received bundles and the conflict queue (slice 4); automatic sync timing
  (slice 4); backups (slice 5); clearing old bundles from the folder (later, with
  backups);
  changing the passphrase once bundles exist (this slice reports the own machine file
  that no longer opens and asks for the old passphrase); a temporary file left by a
  crash mid-write stays in the folder, sealed and ignored.

Decisions (owner, 2026-12-01): the folder is `PV_SYNC_DIR` in `.env`, filled in by the
owner for real use (slice 6), with `PV-Sync` inside; slice 3 syncs on the button and the
command, automatic sync comes with applying (slice 4); a `<machine>.machine.age` file
proves the shared passphrase and refuses a second machine with the same name; the app
never deletes or rewrites a bundle (clearing old ones later, with backups); a missing
number waits and is shown, never skipped.
