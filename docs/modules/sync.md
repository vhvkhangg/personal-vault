# Sync and backup (`sync`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Design and why:
[sync-backup.md](../sync-backup.md). Phase 5 builds this module in slices
([roadmap.md](../roadmap.md) → Phase 5), one section each: the outbox (1), the bundle
format and keys (2), push and pull (3), apply and conflicts (4), resolving conflicts
(5), backup and restore (6), the slice 6 review items (7), a lost bundle of the other
machine (8), restoring past an own lost bundle (9), the real run (10).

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
| A finance category, a ledger entry (`finance.category`, `finance.ledgerentry`) | The row | its own `rev` (finance slices 1 and 2) |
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
On each machine, once: turning sync on gives the machine its name and the shared key, kept in Windows
Credential Manager ("The key and turning sync on" below; until 2026-12-22 a typed passphrase). Admin
shows this machine's name, whether it holds the key, and how many changes wait. Nothing is sent yet
(slice 3); this slice makes the file that will be.

### The `sync` app
- A new app with the label `sync` (approved in ADR-0001). A cross-cutting app: it imports
  `vault` (and reads every row through `vault.internal`, as indexing does: trash,
  tombstones, PRIVATE), never a feature app.
- `Machine` (not synced): one row, this machine's `name` (`[a-z0-9-]`, 1–20, e.g.
  `desktop`, `laptop`) and the last bundle `sequence` (slice 3). The two machines must
  have different names (slice 3 checks the folder).
- The key is never in the database, `.env`, settings or a log: only in the key files and in Windows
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
- Who may hold what it reads: only `sync.records` (and later `vault.replica`) imports
  that read scope, and only the push and pull, the apply (`sync.bundle`) and the
  PRIVATE-only conflict selector (`sync.records`) may import `sync.records` or
  `sync.bundle` (which opens the other machine's records), by import-linter allow-lists
  (`pyproject.toml`), so no endpoint, other app or PUBLIC page can show a record from
  them.

### Use cases
- `turn_on` (command `sync_setup`): the machine name (changing it later is refused once a bundle was
  sent, slice 3) and the key ("The key (S5a)" below). **Checked against the folder before anything is
  saved** (2026-12-21), since a wrong key would seal this machine's identity, bundles, backups and
  images for good: the keys known must open every identity file (`*.machine.age`, this machine's own
  included); a file that cannot be read yet: "Chưa đọc được file của máy “{tên}” trong thư mục đồng bộ.
  Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."; the folder itself: "Không đọc được thư mục
  đồng bộ. Đợi Google Drive tải xong rồi chạy lại; chưa lưu gì."
  The same rule guards the services: while this machine has no identity file in the folder,
  nothing sealed (identity, bundle, backup, image) is written there unless the keys open every other
  machine's identity file; it is reported as the "other passphrase" problem of that machine, and the
  next sync tries again. Once its own file is there, that file must open before anything is sealed,
  the first image key too.
- `make_bundle(changes, *, machine, sequence) -> bytes` and `read_bundle(data) -> Bundle`
  (format, version and schema checked; a wrong passphrase or a damaged file is one
  fixed error, never a partial read). In memory only: no plain file is ever written.

### Privacy
- A bundle holds every record, PRIVATE ones and the trash included (full two-way sync,
  brief §5): it is only ever written encrypted, and only into the sync folder.
- The file name carries the machine name and a number, nothing else.
- The key is never logged or shown; errors never contain it or any record value.
- Records are read through `vault.internal` (every row), never through `api`, `admin`
  or the PUBLIC/PRIVATE selectors; only `sync.records` may read it, and only the modules
  in the allow-list above may read `sync.records`; `sync` exposes no endpoint. The secret and the plain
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
- The cipher is an adapter too (`Cipher`): age's scrypt takes about a second per call on
  purpose, so most sync tests use a fast fake with the same contract (a wrong passphrase
  or a damaged file does not open). The file, wrong-passphrase, accent and whole-database
  round-trip tests keep the real age cipher.
- Name rules; the key goes through the `KeyStore` fake and is never printed.
- Architecture: `sync` imports no feature app; only `sync` and indexing read
  `vault.internal`.

### Deferred
- For slice 3: the push and pull functions get their own `@sensitive_variables()` and
  are added by name to both import allow-lists (never by loosening them).
- Writing and reading the Drive folder, the sequence, checking both machines use the same
  passphrase (slice 3); applying (slice 4); backups (slice 6).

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
- The folder inside Google Drive for desktop the owner chose (S5b below, for example
  `G:\My Drive\PersonalVault`); the app uses `PV-Sync\` in it and creates that if missing.
  None chosen: the button says so and does nothing. Development uses its
  own folder under the dev data dir unless `PV_DEV_SYNC_DIR` is set; tests a temp dir.
  The app never deletes, renames or rewrites a bundle there.
- Files the app reads: `<machine>-<6-digit sequence>.age` and `<machine>.machine.age`.
  Any other name is ignored, never opened.
- `<machine>.machine.age`: this machine's random id, sealed with the passphrase. Written
  at the first push. Reading the other machine's proves both use the same passphrase;
  finding this machine's own name with another id means two machines took the same name,
  and sync stops with that message.

### Push
In one call (Pattern: transactional outbox, 2026-12-21; the backup in between: Slice 6):
0. A bundle still waiting in the database (`OutgoingBundle`) is delivered first.
1. Read the unsent changes and their records in one transaction (`sync.records`).
   Nothing waiting: nothing written.
2. Number N = one more than the highest of this machine's sequence and its own files in
   the folder (a file written before a crash is never overwritten).
3. Seal the bundle, then in one transaction mark those changes sent, store N and keep the
   sealed bundle as `OutgoingBundle`. Another process that pushed meanwhile: nothing is
   recorded ("Đang đồng bộ").
4. Deliver: write it as a temporary file in `PV-Sync\`, then rename it to `<machine>-<N>.age`
   (the rename refuses an existing name, so Drive never uploads half a file and no bundle is
   ever replaced), then delete the row. Stopped before that: the next sync delivers the
   same bytes.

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
| `SyncProblem` | `machine`, `kind` (gap, unreadable, unknown format, other passphrase, newer app, same name, folder; later own passphrase, cannot apply, unexpected), `sequence`, `seen_at` | The latest per machine; cleared when it is gone |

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
- The real app refuses to start, before it creates any file, when the sync folder and the
  data dir are the same or one is inside the other (resolved, case ignored; 2026-12-21):
  "Thư mục đồng bộ (trong file sync-folder.txt) và thư mục dữ liệu (PV_DATA_DIR) không được
  trùng hay nằm trong nhau, vì dữ liệu chưa khóa sẽ lên Google Drive. Xóa file sync-folder.txt
  trong thư mục dữ liệu, hoặc sửa PV_DATA_DIR trong file .env, rồi mở lại app."
- Claude never reads or writes the real
  Drive folder (as for the real data dir); development and tests use their own.

### Tests (written first)
- Push: nothing waiting writes nothing; numbers follow on; a leftover file from a crash
  is not overwritten; a stop at each step delivers the same bytes once; the file opens back
  to the same items.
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
  (slice 4); backups (slice 6); clearing old bundles from the folder (later, with
  backups);
  changing the passphrase once bundles exist (this slice reports the own machine file
  that no longer opens and asks for the old passphrase); a temporary file left by a
  crash mid-write stays in the folder, sealed and ignored.

Decisions (owner, 2026-12-01): the folder is chosen by the owner (since S5b on the page),
with `PV-Sync` inside; slice 3 syncs on the button and the
command, automatic sync comes with applying (slice 4); a `<machine>.machine.age` file
proves the shared passphrase and refuses a second machine with the same name; the app
never deletes or rewrites a bundle (clearing old ones later, with backups); a missing
number waits and is shown, never skipped.

## Slice 4 — Apply received bundles and the conflict queue

### What the owner gets
After "Đồng bộ ngay" (and automatically, below), what the other machine wrote
appears on this one: new and edited records, the trash, deletions, sensitivity. When
both machines changed the same record since they last agreed, nothing is overwritten:
the record waits in a conflict queue in admin, which shows both versions side by side
(resolving it is slice 5). Admin shows how many bundles are applied and
how many conflicts are open.

### Order and units
- `sync_now` becomes push → pull → apply. Apply takes each machine's received, not yet
  applied bundles in sequence order and opens each file again (slice 3 keeps no content).
- One bundle is applied in one transaction, which also sets its `applied_at`: a bundle
  applies whole or not at all, and never twice (the transaction checks `applied_at`
  again, so the button, the timer and the command can overlap safely).
- A bundle that cannot be applied (its file is gone, or it holds data this app refuses,
  below) stops that machine's apply at it, shown as a problem ("gói số N không áp dụng
  được"); later bundles wait.
- Apply writes no outbox change: the other machine already has what it sent (one
  exception since slice 5: a record the other machine brought back, below).

### One item: the rule ([sync-backup.md](../sync-backup.md) → Pull and apply)
Here "local rev" is the record's `rev` on this machine; a record deleted here has the
rev of its tombstone (kept, below); a record never seen has none.

| Incoming | Local | Result |
|:---|:---|:---|
| any | rev = incoming rev | already here: skip |
| upsert | rev = incoming base (none = none) | apply: write the record |
| tombstone | rev = incoming base | apply: delete the record (cascade as a local delete) |
| tombstone | never seen | skip |
| upsert or tombstone | anything else | conflict: local untouched |

- A record with an open conflict stays untouched by later items too, with one exception:
  a hide wins at once (owner, 2026-12-01). When the incoming version of an entry is
  PRIVATE or NSFW and this machine's is not, this machine's entry takes that hide
  straight away (override PRIVATE, NSFW), with its rev unchanged so the conflict still
  waits; keeping this machine's version later keeps the hide. The same holds for an
  image's own Riêng tư mark (owner, 2026-12-21; it also stops being the main image), in a
  conflict and in a received bundle that waits. A **delete** received as a conflict hides
  the entry or image here at once too: its last sensitivity there is unknown (2026-12-21).
  The conflict keeps the newest incoming version. An item that applies by the rule (the other machine
  resolved it) closes the open conflict on its record as "giải quyết ở máy kia".
- Writing a record: an entry's row, its kind's module row, and its children made equal
  to the record (children not in it are deleted); another record: its row. Rows are
  saved as stored (`save_base(raw=True)`, as Django's `loaddata` does): no `save()`
  override, signal or service rule runs, because the other machine already applied them.
  The one exception is a rule that spans records, which two machines can each keep and
  still break together (two category moves that make a loop): a module registers such a
  check in `vault.record_checks`, and a refusal is a clash (finance, 2026-12-13). Such a
  check may read through its module's selectors in PRIVATE mode (it sees the whole
  tree); only its fixed refusal leaves it, and display code never copies the pattern.
  Then the search index is updated for every entry touched (a tag's entries when a tag
  changed), as a local write does.
- Tombstones: this machine keeps the rev of every record deleted here (its tombstone in
  the outbox) or by an applied bundle (`sync.Tombstone`, not synced), so a later change
  based on that deletion ("restore it") applies instead of conflicting. Pruning sent
  outbox rows (later) must keep the latest tombstone of each record.

### What apply refuses (a trust boundary)
Bundles open only with the shared passphrase (age is authenticated encryption), but a
bundle is still checked before anything is written:
- the entity, module and child labels must be synced models of this app; columns must be
  that model's columns (a newer app is already refused by schema; a column missing
  because the sender is older takes the field's default);
- every value goes through its field's own parser and validation (`clean_fields`:
  types, lengths, choices);
- a value that does not fit refuses the whole bundle (above), never a part of it.

### Held back with a conflict
- A rule the database enforces (a unique name: two tags of the same name in one group
  made offline on both machines; one relationship per kind…) that the incoming record
  would break here: a conflict ("trùng với một bản ghi ở máy này"), never a silent merge.
- An item that points at a record this machine does not have after the bundle (held as a
  conflict, or never received): a conflict ("thiếu bản ghi liên kết"), so no bundle
  half-applies. It is tried again when the record it needs arrives or is resolved.

### A delete says what it took (C1 of `docs/plans/sync-safety.md`; owner, 2026-12-21)
A delete takes other records with it (an entry's images, a person's relationships). One the
deleting machine never saw must not vanish in silence.
- A tombstone lists the records its delete took on its machine: ids and the revs known there,
  never a value. The list is made before the delete, kept with the outbox row (and with
  `sync.Tombstone` for a received delete), and travels with every tombstone (format version 3).
- Before a received delete is applied, what it would delete **here** is compared. A record the list does
  not hold at its rev here is new here (added or edited on this machine): the delete is held for the
  owner ("máy kia đã xóa, máy này có thêm thứ gắn với nó"), nothing is deleted, and the entry or image is
  hidden like any delete in a conflict.
- It is compared after the bundle's other items (an image moved or deleted in the same bundle is not
  new) and tried again after each apply, so it goes through once nothing new is left.
- Our own bundles replayed after a restore came from this machine: only a record with a change that is
  not sent yet, or was sent in a later bundle, is new.
- The conflict page counts what only this machine has, by type ("Ảnh: 1"), before the owner chooses; if
  that changed since, the page is stale.
- Once a delete is applied, skipped or taken on the conflict page, it also closes the open conflicts of
  the records its list names, when they are absent here and the held version is one the list covers.
- **Links a delete only empties** (a tag, an account's holder, a film's source) never ask: losing the
  link is what the delete means. A received record that names one deleted here is written without the
  link, as the other machine will have it once the delete arrives; if the delete is undone there, that
  machine sends those records again (Slice 5). In our own replayed bundles such a record waits as a
  missing link instead. So it does while a version that brings its target back waits here:
  it is written whole once that version is, or without the link once the owner keeps the delete. Deleting a tag does not change its entries' rev.
- Known limits (review): undoing a tag's delete does not put the tag back on an entry edited
  after the delete. When the delete itself was in a lost bundle and is then undone, an entry tagged
  on the other machine meanwhile lacks the tag here until its next edit.

### Model (in `sync`, not synced)
| Model | Fields | Notes |
|:---|:---|:---|
| `Conflict` | `entity`, `entity_id`, `kind` (both edited, deleted here, deleted there, deleted there with something new here, never here, clash, missing link), `machine`, `sequence`, `local_rev`, `incoming` (base, rev, operation, record as JSON), `detected_at`, `closed_at`, `closed_how` | One open per record (unique while open) |
| `Tombstone` | `entity`, `entity_id`, `rev`, `deleted_at`, `took` (what went with it: ids and revs) | The latest per record |

### Automatic sync
At app start and every 15 minutes while the app runs: one background
thread in the real app process (the start script), never in development or tests,
calling the same `sync_now`; a failed run is a problem in admin, never a crash.

### Privacy
- `Conflict.incoming` holds a record's content (PRIVATE ones too), like the database
  itself; it is read only through a PRIVATE-mode selector and shown only in admin
  (PRIVATE-only). No count or name of conflicts appears in PUBLIC mode.
- Applied records follow their own sensitivity at once (a record made PRIVATE on the
  other machine is PRIVATE here after apply); search rows are rebuilt from them.
- The writer is a new `vault` module (the write side of `vault.internal`) that only the
  sync apply may import (an import-linter allow-list), like the read scope.
- Logs carry ids and numbers only.

### Tests (written first)
- The rule table, one test per row; both edited; delete vs edit both ways; a sensitivity
  change; out of order (applies in sequence once the gap fills); a duplicate bundle
  (applied once); a restore after a delete.
- Round trip: every synced model written by a bundle equals the sender's rows (the
  slice 2 round trip, now applied to an empty database).
- Refused bundles: unknown model, unknown column, bad value; nothing applied, problem
  shown, later bundles wait.
- Held back: a same-name tag, a missing link; nothing else in the bundle is lost.
- The search finds an applied entry; a PRIVATE applied entry stays out of PUBLIC mode
  (canary); conflicts never appear in PUBLIC mode.
- Automatic sync: the timer calls `sync_now` (a fake clock and timer); a failure is kept
  as a problem.

### Deferred
- Resolving conflicts (slice 5): a hide kept here has this machine's rev unchanged, so
  either choice must keep the hide-wins rule (never un-hide by resolving); backups
  (slice 6); clearing old bundles
  and sent outbox rows (keeping each record's latest tombstone); changing the passphrase
  once bundles exist.
- Known limits: one sync at a time per process (a second one does nothing); a sync
  from the command while the app syncs may report a folder problem once, never losing
  data. The first full sync is one large bundle applied in one transaction.

Decisions (owner, 2026-12-01): applying and the conflict queue are slice 4, resolving
conflicts slice 5 (keep this machine's version or take the other's, for the whole record;
per field later if needed), backups slice 6, the real run slice 8; automatic sync at start
and every 15 minutes in the real app process, never in development or tests; the queue
keeps the other machine's version in the database until resolved; the second machine
starts empty (records made separately on both before the first sync would become
duplicates); a conflict is resolved on one machine only (admin says so); a hide made on
the other machine applies at once even while its record waits in a conflict.

## Slice 5 — Resolving conflicts in admin

### What the owner gets
The conflict page (admin, PRIVATE only) gets two buttons: **"Giữ bản máy này"** and
**"Lấy bản máy kia"**, for the whole record (per field later, if needed). The choice is
applied here at once, the conflict closes with how it was resolved, and the next sync
carries the result to the other machine, where the same record's conflict (if it has one)
closes by itself as "giải quyết ở máy kia". A choice that deletes a record asks once more
on a confirmation page, because the deletion is permanent on both machines.

### One resolution: the rule
"This machine's version" is the record here now (absent if deleted here or never here);
"the other machine's version" is the conflict's newest incoming item (a record, or a
tombstone), whose rev is the **incoming rev**. Either choice is one transaction that:
1. makes the record here equal to the chosen version, with a **new rev** (absent stays
   absent; a record becomes absent by the same cascade as a local delete);
2. records one outbox change whose `base_rev` is the **incoming rev** (upsert, or
   tombstone when the result is absent), so the other machine, which is at that rev,
   applies it by the slice 4 rule; this machine's earlier unsent changes of that record
   are marked sent with it: the resolution carries the record's whole state;
3. removes the record's `sync.Tombstone` row: the resolution's own outbox change now
   gives this machine's rev of it;
4. closes the conflict (`closed_how`: "giữ bản máy này" / "lấy bản máy kia").

| Kind | Giữ bản máy này | Lấy bản máy kia |
|:---|:---|:---|
| cả hai máy cùng sửa | this version wins on both | the other version wins on both |
| máy này đã xoá, máy kia sửa | deleted on both (confirm) | restored here from theirs |
| máy kia đã xoá, máy này sửa | restored there from this one | deleted on both (confirm) |
| máy này chưa từng có | deleted there (confirm) | added here |
| trùng với một bản ghi ở máy này | this version (often absent: deleted there, confirm) | only once the clash is gone |
| thiếu bản ghi liên kết | this version (often absent: deleted there, confirm) | only once the link is here |

- "Lấy bản máy kia" writes the stored record as received (`vault.replica`, as apply
  does). A link to a record deleted here is cut as that delete's cascade will cut it on
  the other machine (a child row naming it dropped, a nullable link set to null), so
  the version taken is the one that will remain. When it still cannot be written here
  nothing changes and the page says so with a fixed text (Messages below): a link not
  here yet, a record that goes with a record deleted here, a clash or a protected link,
  a record deleted here whose delete has not been sent yet (that delete's cascade must
  reach the other machine first, so that bringing it back there sends the links again).
  After a take, records held back for a link to it are retried at once.
- Never un-hide by resolving, an entry or an image: the result is PRIVATE when either
  version is (the hide wins, as in slice 4), and a version deleted on one machine counts as PRIVATE (its
  sensitivity is unknown: fail closed). "Giữ bản máy này" takes the other machine's hide
  again; "Lấy bản máy kia" keeps this machine's hide (NSFW stays NSFW, else the PRIVATE
  override); a record brought back from a delete gets the PRIVATE override; a stored
  version this app no longer reads cannot be taken, and keeping hides the record. The
  other machine receives the hidden result. The owner can un-hide afterwards with the
  normal sensitivity edit.
- What a delete took with it travels again when the record comes back: a delete
  cascades on the machine that made it with no change of its own (credits and
  relationships deleted, an account's holder or a film's source set to null, an entry's
  child rows such as its tag links). So when a record deleted on the other machine is
  brought back (kept here, or taken there and applied here), this machine sends again,
  in the same transaction, every record its delete changed that way: one deleted with it
  as new (`base_rev` none: the other machine has neither it nor a tombstone for it, and
  hidden if it is an entry or an image: deleted there, its sensitivity there is unknown;
  the owner un-hides its images one by one and picks the main one again), one only
  changed with a new rev from the one both share. This is the one outbox write apply
  makes.
- Stale page: the form carries the two revs it showed (here, incoming). If either has
  changed (an edit here, a newer item, a sync that closed it), nothing is written and the
  page says the stale text (Messages below).
- Held back by a clash, retried by itself: like a missing link, a record held for a clash
  is tried again after every apply and applies once the clash is gone (renamed or deleted
  here), closing as "đã áp dụng khi hết trùng".
- Resolve on one machine only (the page says so). Resolving the same record on both
  before they sync makes a new "cả hai máy cùng sửa" conflict; resolving it once on one
  machine ends it.

### What the page shows (Phase 8 review)
Both versions field by field, in the owner's words: the field's Vietnamese name
(`capfirst(verbose_name)`; every shown field has one, a test checks it: "Tạo lúc",
"Vào thùng rác lúc"…), a child group under its plural name ("Tên của mục"…). Left
out: the primary key, `rev`, `kind`, `normalized`, `sha256`, `key` and a child row's
link to its own entry. Values: a choice's label, "Có"/"Không", "—" when empty, a moment
as "18/12/2026 09:30" (local time) and a date as "18/12/2026", a link to an entry as its
primary name ("(chưa có ở máy này)" when missing here), another link as the target's
first of `name`, `name_vi`, `code` (a currency or a country reads its Vietnamese name), else
the id. A
child row reads "Tên: Mèo · Tên chính: Có"; rows are joined by " | ".
Known limit: an amount shows in the currency's smallest unit (150000 for 1 500.00 USD);
sync does not know currencies, and amounts in VND read as they are.

### Messages
| Case | Text |
|:-|:-|
| Any other refusal | Chưa giải quyết được xung đột này. |
| Not found (or hidden) | Không tìm thấy xung đột này. |
| Stale page | Bản ghi vừa thay đổi hoặc xung đột đã đóng. Xem lại rồi chọn lại. |
| Link not here yet | Chưa lấy được bản máy kia: thiếu một bản ghi mà nó liên kết tới. Chờ bản ghi đó đồng bộ về rồi chọn lại. |
| Delete here not sent | Chưa lấy được bản máy kia: máy này vừa xóa bản ghi và chưa gửi đi. Đồng bộ trước rồi chọn lại. |
| Links a record deleted here | Chưa lấy được bản máy kia: nó liên kết tới một bản ghi đã xóa ở máy này. Chọn “Giữ bản máy này” để xóa nó ở máy kia. |
| Clash or protected link | Chưa lấy được bản máy kia: nó trùng hoặc vướng một bản ghi ở máy này. Sửa hoặc xóa bản ghi đó trước, hoặc chọn “Giữ bản máy này”. |
| Stored version not readable | Bản máy kia có dữ liệu mà app này không nhận, nên chỉ giữ được bản máy này. |

### Code
- `sync.services.resolve`: `keep_here(conflict_id, *, mode, seen, now)` and
  `take_there(conflict_id, *, mode, seen, now)` (two functions, no flag); PRIVATE mode
  only (`ConflictNotFound` otherwise, like a hidden id); domain errors with fixed texts.
- `vault.replica` gains the pieces it needs (a new rev on a record kept here, the other
  version written with the hide kept, a hide when unknown, links cut to records deleted
  here, the records a delete changed by its cascade) and the import-linter allow-list
  adds `sync.services.resolve`.
- `vault.services.outbox.record_resolution(entity, entity_id, *, base_rev, rev,
  operation, now)`: marks the record's unsent changes sent and records one change based
  on the other machine's rev (the incoming rev, or none for a record sent again as new).
- `ConflictClosed` gains `kept_here`, `took_there`, `applied_after_clash` (a choices-only
  migration); "đã áp dụng…" only when the held version itself applies, "giải quyết ở máy
  kia" when a newer one from the other machine does. No new model.
- Admin: two POST buttons on the conflict page, a confirmation page for a choice that
  deletes, the outcome as a fixed message; no button on a closed conflict. No API
  endpoint (the UI comes in Phase 9).

### Privacy
- Resolving is a PRIVATE-mode action: the views refuse PUBLIC mode on their own (not only
  through admin's gate), and the services take `mode`.
- Messages and logs carry ids, kinds and fixed texts only; the confirmation page shows
  the record's id and the conflict's kind. The views and services that hold both
  versions hide their locals from error reports.
- The result is a normal record here: its own sensitivity decides what PUBLIC mode sees;
  search rows are rebuilt for every entry touched (a tag's entries for a tag).

### Tests (written first)
- Each kind × each choice (table above): the record here, the outbox change (base =
  incoming rev, the earlier unsent changes marked sent), the conflict closed.
- With the test laptop: the pushed bundle carries one item for the record (base = the
  incoming rev, the new rev, the result); the laptop's answer based on that rev applies
  here; the laptop resolving the same conflict too makes one new conflict.
- "Lấy bản máy kia" refused for a missing link and a clash: nothing changes.
- Never un-hide: every pair of states (PUBLIC, PRIVATE, NSFW, deleted) × each choice
  (an exhaustive table, stronger than sampling this small space); a person hidden here
  by its role stays hidden when its PUBLIC role is taken.
- A record brought back sends what its delete took (credit, relationship, account
  holder), both when kept here and when the other machine's resolution applies here; a
  tag link to a tag deleted here is cut on take; a credit whose person was deleted here
  cannot be taken; a protected delete cannot be taken; a stored version this app no
  longer reads.
- Stale revs refused; a closed conflict cannot be resolved again.
- PUBLIC mode: the views refuse, the services raise not found; the canary stays green.
- A clash held back applies by itself once the local record is renamed.
- `record_resolution` is listed as a recorder in the outbox completeness test; the
  resolve tests check every change it writes.

### Deferred
- Per-field choice; resolving many conflicts at once.
- Closed conflicts keep the other machine's version until old bundles and sent outbox rows
  are cleared (a later slice), which clears both.

Decisions (owner, 2026-12-02): the spec as written; resolving never un-hides (the result
is PRIVATE when either version is); a choice that deletes is permanent on both machines
after a confirmation page; a record held for a clash is retried by itself; no bulk
resolution yet; closed conflicts keep the other machine's version until the cleanup
slice. After review (owner, same day): a version deleted on one machine counts as
PRIVATE, so a record brought back from a delete comes back PRIVATE on both machines.

## Slice 6 — Backups and restore

### What the owner gets
Each machine copies its whole database with every push and at least once a day, sealed with
the passphrase, into
`PV-Backup\` next to `PV-Sync\` in the Google Drive folder, and keeps 14 days and 12
months of copies. Admin shows the last backup and any problem, with a "Sao lưu ngay"
button. After a disk failure or a bad change, `scripts\restore.cmd` puts a chosen
backup back and brings back this machine's own later work from its bundles before it
finishes (Catching up after a restore, below), so at most the changes not yet pushed are lost (about 15
minutes, estimate).

### A backup
1. `VACUUM INTO` a temporary file in the data dir (a consistent copy while the app
   runs), then `PRAGMA integrity_check` on the copy; not "ok": stop with a problem.
2. gzip, seal with the passphrase (the slice 2 cipher), write
   `PV-Backup\<machine>-<YYYYMMDD>-<HHMMSS>.bak.age` (local time) the slice 3 way:
   temporary name, then rename, never replacing a file. Delete the temporary copy.
3. Check the new file: open it with the passphrase, unzip, compare its SHA-256 with the
   copy. Only then record it (`Machine.last_backup_at`, its file name) and prune. A
   file that fails this check is deleted (it is this machine's own, just written).
- Content: the database file as it is (every table, sessions and sync bookkeeping
  included). The sealed image keys are in it; the pictures are not ([media.md](media.md) → Keys in the
  backups). A module that must save something first registers in `sync/hooks.py`; its failure never
  stops a backup. The timer also lets each registered module act after its sync and backup check.
- **With every push** (2026-12-21; a transactional outbox): a push with something to send seals
  bundle N, then records the push and keeps the sealed bundle in the database in one transaction
  (`OutgoingBundle`), then makes a backup, then writes that bundle to `PV-Sync` and forgets it.
  So the newest backup is this machine exactly as it was after bundle N, with its open conflicts,
  choices and hides, and it holds the bundle itself; a restore from it replays nothing of its own.
  - Stopped or refused by Drive anywhere after the record: the next sync delivers **the same bytes**
    first (making its backup first); newer changes go with N+1. A number is never used for two
    contents, so "bundle N is there" always means the restored state has it.
  - `PV-Sync` already holds number N: the same bytes, done; a file that does not open (damaged),
    the app heals itself: it gives N up and sends its records again in N+1; a good bundle with
    other bytes, another machine uses this name: the sync stops with that message and keeps
    everything.
  - What the owner saves meanwhile is in the backup as unsent and goes with the next push.
  - A copy that fails never stops the push (data that leaves the machine is safer): the bundle goes
    out, the backup problem is shown, and catching up covers the gap.
  - Another backup running: the push waits for it, then makes its own.
  - Cost, measured with 10 000 synthetic records: 3–4 s in the background, 15 MB (gzip level 6:
    faster than 9 and no larger). Nothing to send: no copy.
- A restore while the database being replaced still holds a waiting bundle writes it to
  `PV-Sync` first: that push was finished, only its delivery was due.
- A restore of a copy whose waiting bundle N is not the N in `PV-Sync` (an older copy was
  restored in between and pushed its own N) is refused: later hides would come back PUBLIC. It
  says to choose a newer copy.
- When the other machine had applied our bundle and edited a record of it since, and we send that
  bundle's records again, the edit there descends from the version sent: it is old there and
  skipped, with no conflict, unless that version hides the record: then it waits as a conflict
  for the owner (2026-12-22, see "Each record's history"). Nothing is lost.
- Known limit: a manual backup made after N was written but before Drive uploaded it, then the
  disk lost: N is missing for the other machine, which asks for it as for any gap.
- When otherwise: the automatic timer (real app only), at each tick after `sync_now`, makes one if
  this machine has none dated today (local date); a failed sync does not stop it. Also
  "Sao lưu ngay" in admin (PRIVATE only) and `manage.py backup_now`. One backup at a
  time per process, like sync.
- Needs `sync_setup` done and the folder set; otherwise the fixed message, no file.

### Keeping copies (pruning)
Over this machine's own backup files only, by name alone (never opened; the other
machine's are never touched), after a new backup is checked:
- keep the 3 newest files, whatever their day;
- keep the newest file of each of the 14 most recent **days that have a backup** (not
  calendar days: a laptop left off for a month still has 14 copies);
- keep the newest file of each of the 12 most recent months that have a backup;
- delete every other file of this machine. The newest file is always kept.
`PV-Backup` is the only place the app deletes files; `PV-Sync` stays append-only.

### Restore (`scripts\restore.cmd`, the owner only)
A command run with the app stopped, with the real settings (like `start.cmd`); Claude
and Codex never run it (the guard hook refuses it).
- `restore_backup --list`: this machine's backups, newest first, with date and size.
- Before restoring, wait until Google Drive shows `PV-Sync` fully synced (owner guide → 6): a
  new computer that pushes before every own bundle has downloaded could reuse a number.
- `restore_backup <file name>`: refuses when the app answers on its port,
  when this machine's later bundles are missing or unreadable (see below), when the
  file is another machine's, when it does not open with this machine's passphrase, fails the
  integrity check, or has migrations this app does not know (a newer app); each with a
  fixed message and nothing changed. Otherwise it unseals the backup into a temporary
  folder and catches up there from this machine's later bundles (below), then shows the
  backup's date and asks for "yes", then:
  1. moves `vault.sqlite3` and its `-wal`/`-shm` files to
     `vault.sqlite3.before-restore-<YYYYMMDD-HHMMSS>` (+ suffixes) in the data dir,
     never deleting them; a file Windows keeps open makes it stop before anything moves;
  2. writes the caught-up copy as `vault.sqlite3` (temporary name, then rename);
  3. clears its sessions (the owner signs in again).
  Plain copies of the database exist only in temporary folders in the data dir, named by
  the app's own three prefixes (`pv-backup-`, `pv-restore-`, `pv-identity-`, matched exactly;
  nothing else is ever removed); each backup or restore first removes those not changed for
  an hour (left by a crash; one in use is newer). No lock between processes.
  An older backup is migrated by `start.cmd` as usual.
- A new computer: install, `sync_setup --name <the same machine name>` (the key comes from its file), then
  restore; the backup's machine id matches the machine file in `PV-Sync`.

### Fresh numbers after a restore (C2 of `docs/plans/sync-safety.md`, 2026-12-22)
A restored machine may not know all the numbers it used (Google Drive still downloading, or the
last file never seen again), and a number used twice is never read by the other machine.
- So every restore moves on: the next bundle is numbered by the clock (seconds since 2026; above the
  highest own number known in any case), and declares every number above the last own one known at that push
  as given up (Slice 8). The clock keeps two restores of one old copy apart. An own file that shows up
  before that push is still received.
- The other machine first takes the hides of that bundle and applies what it can of the range, closes the
  rest as for any give-up, and sends back what it had applied from it: what the restored machine no longer
  had comes back. Usually the range is empty and nothing is sent.
- The other machine reads every later file of that machine before applying early, so a hide in any of them
  counts first (as when it receives them in order).
- In a later restore, missing own numbers right before the bundle that declares them are not lost; the own pull
  also goes on past them to that bundle, so pushing never stops at such a gap. A refused restore names the exact
  missing runs (`000005-000007, 000012`); only a run that reaches the last number known reads "từ … trở đi".
- A waiting bundle in the restored copy whose file is not in `PV-Sync` is never written under its old number: the
  first push declares from it and carries again what it held. A replayed own bundle that the other machine had given
  up (a declaring bundle above it) is carried again the same way.
- Known limit: a bundle the restored machine lost and the other one could not receive in order (it waits for an
  earlier one) is given up with it, as after any loss on both machines at once.
- Known limit: the clock set back past an earlier restore while Drive still hides that restore's bundles can repeat
  a number; the other machine skips it without a message. A different file under a dropped waiting number is not
  detected either; both need a number used twice, which this slice otherwise prevents.

### Catching up after a restore
Needed only when the newest backup is not the one restored, or never reached Drive: with the
newest one everything of this machine is already in it. Known limits of catching up (review,
2026-12-21; from the code): an own change can wait for ever for a version it already
includes, a false conflict can stay open, and the images of a story deleted there and kept here
since that backup can be lost. Restoring the newest backup has none of them.

`Machine.sequence` in a restored database is the last bundle it had sent; this
machine's own bundles in `PV-Sync` numbered above it (and above any own bundle already
received) hold the work done after the backup. Push sends every unsent change at once,
so the first of them carried every change the backup still held as unsent.
- **The restore command catches up itself**, before the app can start: it first checks
  that every own bundle above the backup's number, up to the highest one in `PV-Sync`,
  is there and opens (otherwise it refuses with the missing numbers and changes
  nothing); then it receives and applies them. So a record hidden after the backup is
  hidden again before anything is shown. There is no way to restore past a missing or
  unreadable own bundle in this slice (owner, 2026-12-08): giving a bundle up needs
  both machines, so it is slice 7 (Deferred).
- Receiving own bundles comes **before this machine pushes** (a push first would raise
  the number past them), in order, gaps waiting, checked like the other machine's; each
  once (`ReceivedBundle` with this machine's name). Receiving the first one marks the
  restored database's unsent changes as sent: they are in it, and sending them again
  would arrive with an old base and make a false conflict on the other machine.
- An own change applies by the normal rule: the rev here is its base or one of its
  `earlier_revs` (a backup taken between two edits of a record before a push). A local edit
  the bundle does not know makes it a normal conflict, never an overwrite; no clock is
  asked (2026-12-21: comparing times could overwrite an edit when a clock was wrong). An own
  change settled here (applied, already here or skipped) is recorded once as sent, in the
  newest own bundle that carried it, so a later "send again" carries it, deletes included. A
  held own change is never closed by its own resend, and a hide in an own version whose rev is
  already here is still taken (review, 2026-12-21). A resend made by "Giữ bản máy này" is
  marked sent only by the push that seals it, never by an own bundle received later, until a
  newer version built on it settles here. Two own versions of one rev keep the stricter hide. Changes
  already here are skipped: the same rev, or a rev anywhere in this machine's own
  history of the record (no time limit; a bundle left by a crash, then edited again).
- Push never holds a change back: a local change to a record with an open own conflict
  is sent as usual (the other machine gets an ordinary conflict, where a hide wins at
  once).
- Own bundles apply before the other machine's. Some own changes were first made on top
  of the other machine's later bundles, so they are held until those apply.
- **A held change whose base now matches the rev here applies by itself** and its
  conflict closes as "applied" (revs never repeat, so this only undoes an order
  problem); retried until a pass applies nothing.
- Catching up never stops the other machine's bundles: they apply as before, and their
  hides take effect at once (`docs/privacy.md`). A change from the other machine based
  on the rev of a held own change was made on top of it, so it continues that held
  change (as a later change continues a held one). A change from the other machine that
  conflicts while the slot holds an own change it does not continue leaves the slot as
  it is, applies its hide at once, and is skipped here (the other machine has both
  versions and settles them; its choice comes back as a continuation). A bundle of the
  other machine is never rolled back for this. So after a restore, a conflict resolved
  since the backup may come back to resolve again; nothing is lost. A bundle
  that still has to wait (its file became unreadable after it was received) is shown as
  a problem with a fixed text, never silently; the hides it carried stay applied here
  while it waits, even over a local unhide (fails closed).
- One bundle per transaction (slice 4); the push runs outside any apply transaction.
- A local unhide cannot beat a hide that waits in a received bundle; `vault` asks
  through a hook that `sync` registers at start-up (Registry), so `vault` imports no
  other app.

Without a restore the only such file is one written before a crash and never marked
sent; its changes are all here already and are skipped.

### Model (in `sync`, not synced)
| Model | Change |
|:---|:---|
| `Machine` | + `last_backup_at`, `last_backup_name`, `backup_problem` (TextChoices: not set up, folder, damaged copy, check failed, other), `backup_problem_at` |
| `ReceivedBundle` | + `pending_hides` (entry UUID, or `<record type>:<id>` for an image → NSFW; ids only; saved at receipt since slice 7) |
| `OutgoingBundle` | new (2026-12-21): `sequence`, `data` (the sealed bundle), `created_at`; at most one row, gone once delivered |
| `SeenBundle` | new (2026-12-22): `machine`, `sequence`, `digest`, `gives_up`, `hides`, `replaced` → Slice 7, Hides read ahead |

### Code
- `adapters.py`: `BackupFolder` (list, read, write new, delete a file of this machine);
  the database copy (`VACUUM INTO`, integrity check) behind a small adapter too.
- `services/backup.py`: `backup_now(*, now)`, `backup_if_due(*, now)`, `prune(...)`
  (a pure function over file names and dates, so it is tested without files),
  `restore(...)` for the command.
- `services/push.py`: the push, its delivery and `sync_now`; it alone calls both `backup` and
  `transfer`.
- `services/transfer.py`: own newer bundles received in pull; apply orders them first. An own
  bundle taken in never closes an open give-up of ours (it may be older than what is owed): the
  next push declares it and sends once more, and the other machine skips what it has.
- Admin status block and button; commands `backup_now`, `restore_backup`;
  `scripts\restore.cmd`; owner guide → 6 for the owner's rehearsal.

### Privacy
- Backups hold PRIVATE records like the database; only sealed files leave the machine.
  File names carry the machine name and a time only.
- Admin shows times, file names and fixed messages only, PRIVATE mode only.
- Logs carry file names and ids only. Claude and Codex never read the real backups (the
  guard hook covers the real sync folder, `PV-Backup` included).

### Tests (written first)
- Backup: a file appears with the right name; it opens back to a database with the same
  rows; a damaged copy (integrity check fails) writes nothing and keeps a problem; not
  set up / no folder: the fixed message; one per day from the timer; a second backup the
  same day from the button is allowed.
- Pruning (pure): 14 days with backups and 12 months, gaps of weeks, several per day,
  the newest always kept, other machines' names untouched.
- Restore round trip into a temporary data dir: the old files moved aside, not deleted;
  rows equal the backup; sessions gone. Refusals: app answering on the port, another
  machine's backup, wrong passphrase, damaged file, newer migrations; each changes
  nothing.
- Catching up: a machine pushes bundles 1..5, a backup taken after 2 is restored, the
  restore applies 3..5 and the result equals the state before the restore; a record
  edited twice around the backup (unsent then, edited again before the push) catches up
  without a conflict; the restored unsent changes are not sent again, and the other
  machine, which edited that record since, gets no conflict; an own change made on top
  of the other machine's later bundle applies after it; a hide made after the backup is
  back before the app starts; a missing or unreadable own bundle makes the restore
  refuse; a local edit made after a bundle was written turns its arrival into a
  conflict, not an overwrite; a local edit (or hide) to a record with an open own
  conflict is pushed and hides it on the other machine; a peer change on top of a held
  own change applies and later peer bundles go on; a peer change that conflicts with a
  held own change it does not continue (a conflict resolved after the backup) is
  skipped, its hide applied, and later peer bundles go on; a peer bundle that waits
  shows a problem, and its hides apply at once; a crash-leftover own file, then an edit
  of the same record, gives no conflict; own bundles are received once.
- Architecture: `vault` imports no other app.
- Every combination of the hide rule (`apply_hide`: here PUBLIC/PRIVATE × incoming
  NSFW or not × record missing), and how several saved hides combine.
- Admin button and status in PRIVATE mode only; the canary stays green.

### Deferred
- Clearing old bundles in `PV-Sync` (after the real run, from real numbers; only bundles
  older than the oldest kept backup could go, since catching up reads them).
- Media files in backups (Phase 7); changing the passphrase; restoring onto a machine
  whose name differs from the backup's.
- **A bundle lost for good** (missing or unreadable), of either machine: slices 8–9
  (owner, 2026-12-08; split 2026-12-09), before the real run. Until then a gap waits,
  shown as a problem, and restore refuses. The open items of the slice 6 review are
  slice 7.

Decisions (owner, 2026-12-08): catching up from this machine's own bundles after a
restore; both machines back up, each its own files; 14 days with a backup + 12 months;
the app deletes its own old backups once the new one is checked; daily through the
timer plus a button and a command; restore by command with the app stopped and the
current database moved aside; clearing old sync bundles and media deferred; no
restore past a missing own bundle (a lost bundle is slice 7, before the real run).

## Slice 7 — The open items of the slice 6 review

### What the owner gets
A restore no longer refuses when two conflicts on one record were resolved on this
machine between the backup and the restore; unhiding an entry that waits for a hide from
the other machine says why instead of doing nothing; a hide received from the other
machine survives a crash followed by a vanished bundle file.

### The four items (owner, 2026-12-09)
1. **Known bug** (`services/apply.py`, the own-bundle rollback for a shared conflict
   slot). After a restore, an own bundle holds record X as an own conflict waiting for
   the other machine's change it was based on (a "keep here" resolution); a later own
   bundle (a second "keep here" of X) waits for the slot; the other machine's changes of
   X conflict with the held own one and are skipped (slice 6 rule), so the later bundle
   waits for ever and the restore refuses although every file is fine (traced by
   reading, not run; the exact sequence is in the plan's test). Fix: once an apply pass
   applies nothing, the lowest own bundle that waits **only** for the slot is applied
   once without the slot protection: its newer own change takes the slot (the open
   conflict keeps the newer version, this machine's record stays untouched); then the
   normal passes resume. Result: the restore finishes, X has one open conflict holding
   this machine's newest version, and nothing is lost.
2. **A refused unhide**: when a hide waiting in a received bundle changes what the
   owner asked (`set_sensitivity` in PRIVATE mode), nothing is written and a domain
   error says "Mục này đang chờ lệnh ẩn từ máy kia: đồng bộ xong rồi thử lại." Today it
   silently writes something else or nothing.
3. **Hides saved at receipt**: a peer bundle's verified hides are stored with its
   `ReceivedBundle` row when it is received (not only once it has to wait), so a crash
   before apply followed by a vanished file still keeps them. Applying the bundle clears
   them, as today.
4. **A missing test**: after a skipped peer change (it conflicts with a held own change
   it does not continue), later peer bundles still apply.

### Privacy
- Item 2 keeps the slice 6 rule (a local unhide cannot beat a waiting hide); only the
  answer changes. Item 3 keeps hides longer, never shorter (fails closed).
- The error text names no record; logs carry ids only.

### Tests (written first)
- Item 1 end to end through `restore_backup`, with the test laptop: the scenario above
  refuses today; after the fix the restore finishes with the result above, and a
  following sync from the laptop goes on.
- Item 2: each way an unhide can be changed by a waiting hide (PUBLIC asked while a
  PRIVATE hide waits; not NSFW asked while an NSFW hide waits) raises and writes nothing
  (no new rev, no outbox change); a request the waiting hide does not change works.
- Item 3: receive a peer bundle with a hide, stop before apply, delete the file: the next
  sync keeps the entry hidden and shows the problem.
- Item 4 as stated.

### Settled in the build (review, 2026-12-09)
- Only a slot held by an own change is taken; a slot holding the other machine's version
  keeps its protection, so a restore still refuses (as in slice 6) until the other
  machine's bundle that frees it arrives.
- Hides saved at receipt are enforced in the receipt transaction. Like slice 6's waiting
  hides, an entry already PRIVATE by its module default gets the PRIVATE override this
  way, with no new rev and no outbox change; it stays when the item then conflicts or is
  skipped (fails closed).
- The unhide guard refuses even a request equal to the fields here, and is tested over
  every combination (waiting hide × override × NSFW).
- Known limit (inference): a hide is judged at receipt against this machine's state
  before earlier bundles of the same pull apply, so a trial write that clashes with a
  unique value an earlier bundle would free counts as a hide (fails closed); it stays
  only if that item then conflicts or is skipped.

### Hides read ahead (owner, 2026-12-21: hide at once, even if sometimes too much)
What a file of the other machine hides or deletes is hidden here as soon as that file can be read,
even while it waits or a file before it is missing.
- **A waiting delete hides**: a tombstone of an entry, or of a type with its own private flag
  (images), counts as a PRIVATE hide in `verified_hides`. Only in the other machine's bundles: a
  local hide for a delete in our own given-up files would clash with the peer's send-back.
- Moving to the trash is not a hide: a PUBLIC entry stays PUBLIC in the trash.
- **Files that cannot be received yet** (after a gap or an unreadable file; an identity file, ours
  or the other machine's, does not open; our own push failed on the folder) are remembered in `SeenBundle`:
  their hides, `gives_up` and SHA-256. It is never a receipt. The digest saves opening a file again
  (~2 s each, verified); a file with other content is opened again and its hides are added, never
  taken away.
- These hides act as any waiting hide (enforced, and they guard an unhide). They end only with a
  receipt: of that number (merged into the row's `pending_hides`; when the file was replaced since, a hide it no
  longer holds is inherited like a given-up one; the same bytes read again count as they are now), or of a bundle that gives it up
  (inherited with the others).
- A remembered file that vanished proves a bundle is missing: the problem line and its "nhờ gửi
  lại" button stay.
- Known limits: with the identity file or our folder failing, reading ahead stops at the first file
  that does not open. A restored copy older than the reading, when the file has vanished too, does
  not know the hide (C4 of `docs/plans/sync-safety.md`). A given-up delete that was sent again, then
  undone by the other machine, comes back hidden (fails closed; the owner unhides it).

## Slice 8 — A bundle of the other machine lost for good

### What the owner gets
A bundle that will never arrive (missing from `PV-Sync`, damaged, or refused) no longer
stops sync for ever. On the machine that waits, the problem line in admin gets a button
**"Gói N đã mất hẳn: nhờ máy kia gửi lại"**; the next syncs carry the request to the
machine that wrote it, which sends again, as one bundle, the current state of every
record its lost bundle and the ones after it held; the waiting machine then gives up the
lost numbers and goes on. Nothing is overwritten without the rule table; a hide is never
lost by giving up a bundle.

Two words used below: **W** is the machine whose bundles are lost (the writer), **R**
the other one.

### Why "send again" and not "skip" (a choice, owner)
Skipping alone leaves R without what the lost bundle held, while W has it: the two
machines would differ in silence until someone edits that record again. Only W can
repair it, so W sends again. Asking is safe even if the bundle was only slow: W's resend
holds everything the skipped numbers held (estimate: it only costs a larger bundle).

### Each record's history (format version 2)
- Every item gets `earlier_revs`: revs its record passed through on the sender before
  `rev`, other than `base_rev`. A normal push puts the revs inside the chain it
  coalesces (often none); a resend puts the record's **whole known history**: every
  `base_rev` and `rev` of this machine's outbox changes of the record and every rev of
  it applied here from the other machine (`AppliedChange`, below).
- The rule table gains one case: an upsert or tombstone **applies when the rev here is
  its base or one of its `earlier_revs`** (the sender's version descends from what is
  here). Everything else is unchanged; a rev here outside the history stays a conflict.
  This is what lets a resend arrive on a machine that has the record at any earlier rev
  without a false conflict.
- A resend or send-back item has `base_rev` null: its `earlier_revs` say where it may
  apply (absent and never seen, or at any rev of its history); anything else is a
  conflict as today (plan, 2026-12-09).
- An incoming version that this machine's own later edits descend from (its outbox chain) is old and
  skipped (2026-12-22; it was own bundles only, which made a false conflict when a record was sent again
  after the other machine had edited it). From the other machine only when it hides nothing here: a hide
  was already put on the record at receipt, so such a version still waits as a conflict and the hide is
  never undone or kept in silence.
- New header fields: `gives_up` (a number or null: "I give up my bundles from this
  number up to this one; this bundle carries again what they held") and `asks`
  (machine → number: "please give up your bundles from this number"). A bundle may now
  hold no item when it carries a header field.
- `version` becomes 2; version 1 is refused as "gói lạ" (no real bundle exists yet:
  assumption to confirm).

### Lost on the way: R asks, W sends again
1. **R, the owner**: the problem line for W at number N (kinds gap, unreadable, unknown
   format, cannot apply) has the button; a confirmation page explains what happens.
   R records `GiveUp(machine=W, from=N, asked_at)`. Not offered for "passphrase khác",
   "app mới hơn", "trùng tên máy" (sending again cannot fix those).
2. **R's next push** carries `asks: {W: N}` (a bundle with no item if nothing waits),
   once. The button stays on the line while R waits and asks again (the ask or the
   resend lost too); W acts on every ask.
3. **W, on receiving it** (not applying: the ask must reach W even while that bundle
   waits behind one W cannot apply): if N is above W's own highest number, it is ignored
   (logged). Otherwise W records `GiveUp(machine=W, from=N)` to declare (a pending one
   takes the lower number), shown in admin as "Máy kia nhờ gửi lại từ gói N: gửi ở lần
   đồng bộ tới".
4. **W's next push** (number B) carries `gives_up: N` and, besides the unsent changes,
   one item per record changed by W's bundles numbered N or more (`SyncChange.bundle`,
   below), each with its current state and whole history. Those changes get `bundle =
   B`, so a later give-up from B sends them again.
5. **R's pull**, stuck at N: opens W's later files in order, skipping unreadable ones,
   until one declares `gives_up` ≤ N. Found at B: what can be applied
   is applied, every other W number from N to B−1 received is **given up**
   (`ReceivedBundle.given_up_at`), B is received, and the pull goes on after B. Not found: still stuck, shown as
   "đã nhờ W gửi lại từ gói N; chờ W đồng bộ".
6. **R, on applying B** (or any bundle with `gives_up`): applies the items by the rule
   table; then records `GiveUp(machine=W, from=N, before=B)` to send back what it
   received from W's bundles in [N, B) (next section, step 3). A range with nothing
   applied yet sends nothing; an item of it applied later (a held item, a conflict
   taken) clears its `resent_in`, so the next push sends the range again (Phase 5
   review).

### Hides are never lost by giving up (`docs/privacy.md`)
- A received bundle given up before it applied may hold saved hides (`pending_hides`):
  each moves to the saved hides of the bundle that gives it up (B; NSFW wins when both
  hold one), so it stays enforced, and guards an unhide, until B applies, as any waiting
  hide. B brings the writer's current version, hide included, by the rule table. An
  entry here that B does not carry (the writer lost it, slice 9) also gets the hide as a
  local change (new rev, outbox change), so the other machine gets it too. A local change
  for an entry B carries would only make a false conflict on both machines; a stamp alone
  is undone by a held version applied later (review; owner, 2026-12-09). The owner can
  unhide afterwards.
- A refused bundle (cannot apply): the hides of its items that pass the checks are
  saved and enforced too; a refused item is skipped and the others' hides still count
  (`verified_hides`). The refused item's own hide is not taken (Known limit, slice 8).
- A resend applies the sender's current version, sensitivity included, by the normal
  rule; a hide made here after (a new local rev) makes it a conflict, where the hide
  wins as before.

### Model
| Model | Change |
|:---|:---|
| `vault.SyncChange` | + `bundle` (int, null): the last own bundle that carried it (push, own receipt, catching up). Rows sent before this slice keep null |
| `sync.ReceivedBundle` | + `given_up_at` (null); a given-up row also gets `applied_at` so nothing applies it |
| `sync.AppliedChange` | new: `machine`, `sequence`, `entity`, `entity_id`, `revs` (base, earlier and rev of the item, ids only); one per item applied here (apply, retry of held items, "Lấy bản máy kia") |
| `sync.GiveUp` | new (slice 9 uses it too): `machine` (whose bundles), `from_sequence`, `before_sequence` (null until declared), `asked_at`, `asked_in`, `declared_in`, `resent_in` (this machine's bundle numbers, null until sent) |

### Privacy
- Resend items are bundle items: sealed, PRIVATE records included, never logged.
  `AppliedChange` and `GiveUp` hold ids, revs and numbers only.
- The button, confirmation page and status lines are admin (PRIVATE only) and show
  machine names, numbers and fixed texts only.

### Tests (written first)
- Rule: a rev here equal to one of `earlier_revs` applies (upsert, tombstone); outside
  the history stays a conflict; every existing rule-table test still passes.
- With the test laptop: laptop bundle 3 missing (then: damaged; refused) → desktop asks
  → laptop's bundle carries `gives_up: 3` and the records of 3..5 → desktop gives up
  3..5, applies it and equals the laptop; desktop's local edits made meanwhile conflict,
  never lost; bundle 3 arriving late after all (before and after the resend) gives no
  false conflict.
- An ask above the writer's highest number is ignored; a second loss (the resend bundle
  itself lost) is recovered by asking again from it.
- A given-up bundle's saved hides stay enforced until the resend applies; those the
  resend does not carry become local hides sent to the other machine.
- The canary stays green; admin in PRIVATE mode only.

### Deferred
- Giving up automatically after some time (the owner asks, by the button).
- Known limit: if both machines lose a bundle at once, an ask inside a bundle given up is
  lost; the owner asks again.
- Settled in slice 9 (→ Slice 9 → Hides, Send-backs): a hide of an entry not here that
  the resend does not carry ended when the resend applied, so a held version of it
  applied later showed unhidden; a send-back bundle lost twice lost its content. Slice 9
  also adds the tests of a held conflict after the resend applied and of a second
  give-up of a waiting resend carrying moved hides.

### Settled in the build (review, 2026-12-09)
- Three review rounds. Round 1: a given-up hide made a local change for an entry the
  resend carries, a false conflict on both machines. Round 2: a stamp alone was undone
  by a held version applied later. Final rule: the hides move to the resend's saved
  hides (Hides are never lost by giving up, above).
- The ask is noted at receipt; the pull scan, stuck at S, receives only a later file
  whose `gives_up ≤ S`; an ask, a declaration or a send-back writes a bundle with no
  item. One open `GiveUp` per machine (a partial unique constraint).
- Known limit (kept, owner 2026-12-09, Phase 5 review; revisit after slice 10, since
  closing it is a privacy rule change): files the pull scan opens
  and skips are given up without taking their hides, so a hide in one of them counts
  only if the resend brings it (as before this slice: files after a gap were never
  received). A refused item's own hide is not taken either.

## Slice 9 — Restoring past an own lost bundle

### What the owner gets
After a disk failure, `restore_backup <file> --give-up` restores past this machine's own
lost bundle; the other machine sends back what it had received from the given-up
bundles (slice 8's resend, `GiveUp`, `AppliedChange`).

### The restore
1. `restore_backup <file>` still refuses when own bundles above the backup are missing
   or unreadable, and now names `--give-up`. With `--give-up` it lists the numbers it
   will give up (the first lost one **and every own bundle after it**) and says that
   what the other machine has not received from them is lost; then "yes".
2. It applies own bundles below the first lost one (as slice 6), marks every own number
   from it up to the last own number known (highest own file, or this machine's
   number when its database survived) as given up, takes the hides of the readable
   given-up files as local hides (Hides, below), records `GiveUp(machine=self, from=K)` to
   declare, and finishes the restore. The next push (number B) carries `gives_up: K`.
3. **R, on applying B**: gives up W's numbers in [K, B) not applied yet, then sends
   back, in its next push, one item per record it applied from W's bundles in [K, B)
   (`AppliedChange`), each with its current state and whole history. W applies them by
   the rule table and gets back what R had received.
- Own bundles after the first lost one are given up even if readable: applying them
  over a missing base needs rules this slice does not add (the usual case is the last
  bundle lost with the disk; nothing follows it).

- The declaration has no admin line (the command printed the numbers); a pending one
  from an ask keeps its "Máy kia nhờ…" line and the lower number.
- A still-waiting own bundle (readable, not applicable) refuses as in slice 6, without
  naming `--give-up` (giving up would not help). `--give-up` with nothing lost is a
  normal restore.

### Hides
- The hides in the readable given-up own files (read fail-closed: a version whose trial
  write fails here counts as a hide, e.g. a "Chính tôi" moved inside them) are taken as
  local hides (slice 8 rule),
  only where they change something: an entry here not yet hidden as asked gets the hide
  as a local change (new rev, outbox change); one already hidden is left alone; an
  entry not here keeps the hide saved (next bullet) until it arrives. "Already hidden"
  counts only a real state: not when a waiting bundle's saved hide or an open conflict
  could explain it (those stamps are provisional and fail closed on a clash), which
  then gets the local change too (review round 3).
- **A saved hide of an entry not here outlives its bundle** (both machines; fixes slice
  8's leftover): when a bundle applies, its saved hides of entries still absent stay on
  its row; once such an entry is written (a held version retried, "Lấy bản máy kia", a
  send-back), it gets the hide in the same transaction and the hide leaves the row. Hides
  only grow (fails closed).
- **A taken hide that is not honoured becomes a local change** (review, owner
  2026-12-09): a hide moved to B from given-up bundles (slice 8) or kept for an absent
  entry, when B applies a version without it or the entry arrives without it, is written
  as a local change (new rev, outbox change), never a stamp alone: a stamp is undone by
  the other machine's next edit, and a restored writer no longer has the hide. Honoured
  means B carries an upsert of that entry whose own version holds the hide (NSFW for an
  NSFW hide), whatever its outcome here (applied, skipped, conflict, held); a tombstone,
  a version without it, or one whose sensitivity cannot be judged here (no explicit NSFW
  or PRIVATE override, and its trial write fails) is not (review rounds 2 and 4: the
  waiting stamp made every other outcome look honoured; not honoured only costs a local
  change, so it fails closed). B's own hides are not affected. Cost: an unhide the writer
  made inside the given-up bundles is undone once (the owner unhides again).
- Known limit: a hide made after the backup and lost with the disk and the lost bundle
  is back only when the other machine's resend arrives (as any unsent change lost
  today).
- Known limit (inference): when R had applied the given-up bundle holding the hide, W's
  local hide meets R's later version: one conflict on each machine, the entry hidden on
  both; the owner keeps either, nothing is lost. A stamp without a new rev would avoid
  it, but then a hide R never received (R stuck before it) would never reach R.
- Known limit (inference): if the first own bundle after the backup is the lost one and R
  had applied it and the record changed again since (R's edit, or W's in a later bundle R
  applied), the backup's unsent changes go again and make a conflict on R (R keeps its
  version; nothing is lost).
- Known limit (review): a given-up own hide, or a kept hide whose entry arrives, of an
  entry already PRIVATE by its module default makes no local change, so its PRIVATE pin
  is not kept; a later change of the default (a Person's role) can show it. Waiting
  hides still pin it (slice 7).
- Known limit (review, fails closed): when a waiting B is itself given up, all its saved
  hides move on as taken hides, its own trial-write false hides (slice 7) included, so
  one of those can become a durable local hide. The same holds for a given-up own file
  whose PUBLIC version clashes on its trial write here (the owner unhides it).

### Send-backs
- A send-back is sent again when its bundle is given up: a declaration from N also
  carries the records of every send-back sent in a bundle ≥ N (closes slice 8's "lost
  twice").
- A lost declaration is declared again (Phase 5 review): when the other machine asks
  from N and an own declaration went out in a bundle ≥ N, the new declaration starts at
  that declaration's first lost number, so the other machine still sends back what it
  had applied from it.
- Known limit (review, inference): if the declaration only looked lost (Drive slow),
  the other machine applies it and later the repeat, and sends the same range back
  twice; an edit here between the two makes one conflict, nothing is lost (as the late
  file in slice 8, step 6).
- Known limit (review): "Giữ bản máy này" that deletes a record leaves the items held
  for a missing link to it open; the owner keeps each one.

### Tests (written first)
- Restore `--give-up`: own 4 missing, 5 readable → restored to 3, 4..5 given up, a hide
  in 5 kept; the other machine, which had applied 4 and 5, sends them back and the
  restored machine ends equal to it (except the hidden entry's conflict, above); one
  that had not loses them, as announced.
- `--give-up` is part of `restore_backup`, run by the owner only (the guard hook).
- A saved hide of an absent entry: held version written later shows hidden; a send-back
  lost twice is sent again; slice 8's two leftover tests.

### Settled in the build (review, 2026-12-09)
- Five review rounds, all on hides: (1) a kept hide was a stamp alone and a moved hide
  was dropped when B brought an older version → `ReceivedBundle.taken_hides` (additive
  migration, owner) and local changes; (2) the waiting stamp made every outcome look
  honoured → "honoured" judged on B's own version; (3) a provisional stamp (waiting hide,
  open conflict) faked "already hidden" → such an entry gets the local change; (4) the
  given-up own files were read fail-open (a review instruction's error) → fail-closed
  again, and a child-less trial write that only saved false conflicts was removed.
- Order of the restore: the given-up rows K..L are written first (an ask from K pulled
  during the restore is noted), own bundles below K replay, then the hides are taken
  (their changes base on the replayed rev).
- A moved hide of an entry B does not carry no longer becomes a local change at receipt
  (slice 8): it waits with B and is settled by the one rule when B applies.
- The restore declaration has `asked_at` null (no admin line); an ask meeting it sets
  `asked_at`. `note_ask` compares with the highest own number known, received included.

### Deferred
- Applying own bundles found after a lost own bundle (they are given up).

Decisions (owner, 2026-12-09): split into slice 7 (the slice 6 review items, the restore
bug first), slice 8 (a bundle of the other machine lost), slice 9 (restoring past an own
lost bundle), slice 10 the real run; the writer sends again rather than the receiver only
skipping; bundle format version 2 (`earlier_revs`, `asks`, `gives_up`), version 1
refused (no real sync has run); restoring past an own lost bundle
gives up every own bundle after it too; a given-up bundle's waiting hides become local
hides; never give up automatically, only by the owner's button. With the slice 9 plan:
a saved hide of an absent entry outlives its bundle; given-up own hides become local
changes only where they change something (accepting one conflict per machine when the
other machine had them); a send-back is sent again when its bundle is given up.

## The key and turning sync on (S5 of `docs/plans/sync-safety.md`, 2026-12-22)

### What the owner gets
Nothing to type or remember. On the sync page (admin now, Phase 9 later), before sync is on: the
folder the app found and the name it proposes for this machine, and one button "Bật đồng bộ". On the
second machine the same page says it will join the machine already in the folder; the same button.
No passphrase, no `.env`, no command. Built in two slices: **the key** (S5a), then **turning on from the
page** (S5b).

### The key (S5a)
- The app makes the key itself: `pv1-` + the UTC time (`yyyymmddhhmmss`) + `-` + 52 base32 characters
  (32 random bytes, `secrets`), e.g. `pv1-20261222083000-K7QF…`. It is used exactly where the passphrase
  was: sealing does not change (age passphrase), so bundles, identity files, backups and image keys keep
  their format.
- **Each key has its own file** in the sync base folder (the folder holding `PV-Sync`, `PV-Backup`,
  `PV-Media`): `PV-Chia-khoa-<yyyymmdd of the key>-<its first 8 random characters>.txt` (when another key
  holds that name, the whole random part), written once with the fixed text below and never rewritten,
  replaced or removed by the app. A key file is the source; the ring in Windows Credential Manager (the
  entry that held the passphrase, one key per line) is each machine's copy: at most 15 keys (the
  oldest that have a file; a line with no file yet is always kept, so none is lost), repaired from the files at the next read when a write was lost
  or failed (a failure is logged without the key, never an error).
- **The keys known** are the union of that ring and every well-formed "Chìa khóa: pv1-…" line in every
  readable `PV-Chia-khoa*.txt` (copies Drive renamed in a clash included; any other line is ignored). One
  service reads them for every use (sync, backup, restore, apply, a new image key) and writes back what is
  missing (opening an image key tries the ring first, reads the files only when that fails, and writes
  nothing, so a stalled Drive never holds up a picture kept here; 2026-12-22): the ring gets the union; a generated key the ring has but no file holds gets its file (a ring
  line that is not a generated key, such as an old passphrase, is never published). Repairs run only once
  the machine is set up; turning on reads without writing until its checks pass. The status page only
  compares the ring with the key files (S5b). A folder that cannot be read leaves the ring as it is; opening
  still works with the ring when a file cannot be written, only sealing waits.
- **Order**: by the time inside the key, then by text (a ring line that is not a generated key, such as a
  test secret, comes first). Opening tries each in turn. **Sealing uses the oldest key that has a key file
  in the folder** (read back after writing), so the other machine can always get it; if no key has a
  file and none can be written, nothing is sealed (the folder error). Two keys appear only when both
  machines turned on before Drive caught up; both are kept, and both machines end up sealing with the
  older one.
- **Turning on decides the key**, counting generated keys only (an old passphrase alone could never seal): keys
  known → use them. None, and the folder holds no file in `PV-Sync`, `PV-Backup` or `PV-Media` and no
  `PV-Chia-khoa*.txt` → make one (first machine). None, but the folder already holds data, or a key file
  that gives no key yet → nothing is saved: "Thư mục đồng bộ đã có dữ liệu nhưng chưa thấy chìa khóa. Google Drive đang tải thì đợi một lát
  rồi bấm lại; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục này." Order: the key file
  (new key only, read back), then the machine in the database, then the ring; the identity file is claimed
  at the first sync, as today. Turning on again on a machine already set up keeps its machine and name.
  The rule that nothing is sealed before the keys open every other machine's identity file stays (slice 2).
- The key file (UTF-8), fixed text, then the key:

  ```
  Đây là chìa khóa của Personal Vault. Nó mở các gói đồng bộ, bản sao lưu và ảnh trong thư mục này.
  Đừng xóa hay sửa file này. Ai có file này thì đọc được dữ liệu của bạn.
  Máy mới hoặc máy hỏng: cài Personal Vault, bật đồng bộ với thư mục này; app tự lấy chìa khóa ở đây.
  Có thể có vài file chìa khóa (hai máy bật đồng bộ cùng lúc): giữ tất cả.
  Không có app: mỗi file .age mở được bằng chương trình age (age-encryption.org), dùng chìa khóa làm
  passphrase. Bên trong là gzip: gói đồng bộ là JSON, bản sao lưu là SQLite. Ảnh trong PV-Media mở bằng
  khóa ảnh trong PV-Media/keys (cũng mở bằng chìa khóa này).

  Chìa khóa: pv1-…
  ```
- Messages (fixed): own identity file that no key opens: "Chưa mở được file nhận diện của máy này
  bằng các chìa khóa đang có. Google Drive đang tải thì đợi một lát; nếu vẫn vậy, chép các file
  PV-Chia-khoa từ máy kia vào thư mục đồng bộ." Another machine's identity file: "Chưa mở được dữ liệu
  của máy kia bằng các chìa khóa đang có. Google Drive đang tải thì đợi một lát; nếu vẫn vậy, chép các
  file PV-Chia-khoa từ máy kia vào thư mục đồng bộ." Not set up: "Máy này chưa bật đồng bộ: bấm “Bật
  đồng bộ” ở trang Đồng bộ." A bundle no key opens: "gói số {sequence} không mở được (file hỏng, chưa tải
  xong hoặc thiếu chìa khóa của máy kia)". A refused restore that lists own bundles it cannot open adds:
  "Google Drive đang tải hoặc thiếu file PV-Chia-khoa thì đợi rồi thử lại trước khi bỏ hẳn." No owner text
  mentions a passphrase or `sync_setup`.
- A folder or file that cannot be read is never taken for a missing one: sync, backup and turning on stop with
  the folder error. Only the read-ahead of hides skips the one unreadable file and reads the rest.
- `manage.py sync_setup` stays for tests and emergencies, without a passphrase: `--name` (optional; the
  proposed name otherwise). `--passphrase-only` is removed. Code names that say passphrase now mean the
  keys.
- Privacy: the key is never logged, shown on a page or put in the database or a URL; it lives in
  Credential Manager and the key files only (owner, 2026-12-21: a leak is the lesser harm than a lost key).
  `sensitive_variables` covers it as it covered the passphrase.
- Known limits: a key is lost only when its file and every machine holding it are lost. Credential
  Manager holds about 15 keys; more are read from the files each time. Restoring onto a new machine from
  the page is S8 (C9); the command needs turning on first, as today.

### Turning on from the page (S5b)

#### How the owner uses it
The sync page is admin → Đồng bộ → Máy này (Phase 9 moves it).
1. **First machine.** Google Drive is installed. The page shows "Bật đồng bộ", the folder
   `G:\My Drive\PersonalVault` already chosen, under it "Đây là máy đầu tiên: app sẽ tạo thư mục và chìa khóa.",
   the name `desktop-7f3a9c`, and one button "Bật đồng bộ". Pressed → "Đã bật đồng bộ cho máy
   “desktop-7f3a9c”. Lần đồng bộ đầu tự chạy trong 15 phút tới; muốn chạy ngay thì bấm “Đồng bộ ngay”."
2. **Second machine.** The same page; under the folder: "Máy này sẽ nối với máy “desktop-7f3a9c” đã có trong
   thư mục." The same button.
3. **Drive not installed.** "Chưa thấy Google Drive for desktop trên máy này. Cài và đăng nhập Google Drive rồi
   bấm “Tìm lại”, hoặc dán đường dẫn một thư mục khác." The owner pastes `"E:\Dong bo\PersonalVault"` (the
   quotes Explorer adds are dropped), presses "Xem thư mục này", sees the folder chosen with what will happen, then
   presses "Bật đồng bộ".
4. **Drive moved** from `G:` to `H:`. The page says "Không thấy thư mục đồng bộ “G:\My Drive\PersonalVault”. Mở
   Google Drive rồi tải lại trang; nếu thư mục đã chuyển chỗ, bấm “Đổi thư mục”; nếu lỡ xóa, lấy lại từ thùng
   rác của Google Drive." "Đổi thư mục" offers `H:\My Drive\PersonalVault` with "Có dữ liệu đồng bộ của máy
   này.", one button "Dùng thư mục này" → "Đã đổi thư mục đồng bộ."

#### The folder is kept by the app
- The chosen sync base folder is one line (UTF-8) in `sync-folder.txt` in the data dir: a property of this
  computer, so a restored database never brings the other machine's path. It is read at every use (no restart)
  and replaced whole (temporary file, then rename). `PV_SYNC_DIR` is no longer read.
- Development and tests keep their fixed `SYNC_DIR`: the only folder offered, no other path accepted ("Bản chạy
  thử dùng thư mục cố định, không đổi được."), and `sync-folder.txt` neither read nor written.
- No file, or a line that is not a full path: no folder chosen ("Chưa chọn thư mục đồng bộ: mở trang Đồng bộ để
  chọn."). A file that cannot be read is the folder error, never "not chosen".
- The kept folder is checked again at every use: inside the vault or overlapping the data dir (the vault moved,
  the file was edited) it is the folder error, and the page still offers another folder.
- **A chosen folder that is gone is never made again**: only turning on or changing the folder creates it. Later
  a missing folder is the folder error for sync, backup and pictures (nothing sealed, nothing written, the ring
  still opens), or a moved Drive would leave the app writing to a place nobody syncs.
- The app refuses to start when the data dir and the chosen folder hold each other, or when `sync-folder.txt`
  cannot be read, each with a message that says which file to change.

#### Finding Google Drive
- Candidates: `<X>:\My Drive` and `<X>:\Drive của tôi` on each drive that is not a network or CD drive (a dead
  network drive can hang for seconds), and the same two names in the user's home folder (mirror mode). Drive
  shows itself as a fixed disk (verified on the desktop, 2026-12-22); the Vietnamese name follows Google's
  localized folder names (inference; the path field covers any other name). One that already holds
  `PersonalVault` comes first, then drive letter, then home. Each proposes `<candidate>\PersonalVault`.
- Chosen: look for the folders by name. Rejected: Google's registry settings and its local database, which hold
  the mount point only when set by hand or in an undocumented form.
- Several found: all are listed, the first one chosen. "Tìm lại" loads the page again. Looking creates nothing.

#### What the page says about a folder
| The folder | Text under it |
|:---|:---|
| Not there, or no sync data | "Đây là máy đầu tiên: app sẽ tạo thư mục và chìa khóa." |
| Identity files of other machines | "Máy này sẽ nối với máy “a” đã có trong thư mục." (several: "các máy “a”, “b”", by name) |
| Sync data or a key file, no identity file | "Thư mục đã có dữ liệu đồng bộ: máy này sẽ dùng chung." |
| Cannot be read | "Chưa đọc được thư mục này. Đợi Google Drive tải xong rồi bấm “Tìm lại”." |
| Changing folder: holds this machine's name | "Có dữ liệu đồng bộ của máy này." |
| Changing folder, the machine settled, name absent | "Không có dữ liệu đồng bộ của máy này." |

The text is a preview; the button checks everything again (S5a "Turning on decides the key").

#### Which path is accepted
A pasted path is trimmed and loses the quotes around it. Refused, with nothing written:
- empty: "Dán đường dẫn thư mục vào ô.";
- not a full path on a drive letter (a network share, `\\?\C:\…`), or with a control character: "Đường dẫn phải đầy đủ, bắt đầu bằng ổ đĩa. Ví dụ: G:\My
  Drive\PersonalVault.";
- neither it nor its parent exists, or a character Windows forbids: "Không thấy thư mục này, cả thư mục chứa nó cũng không có. Kiểm tra lại đường
  dẫn." (only the last folder is ever created);
- a file: "Đường dẫn này là một file, không phải thư mục.";
- the same as, inside or around the data dir: "Thư mục đồng bộ và thư mục dữ liệu của app không được trùng hay nằm
  trong nhau, vì dữ liệu chưa khóa sẽ lên Google Drive. Chọn thư mục khác.";
- the same as or inside the Obsidian vault (hard rule 3): "Không dùng thư mục trong vault Obsidian: app chỉ đọc
  vault, không ghi vào đó. Chọn thư mục khác."

#### Turning on and the name
- Order: every check, then the folder and the new key's file, `sync-folder.txt`, the machine, the ring. A stop
  half-way is finished by pressing again: the key is taken from its file. Turning on, changing the folder and
  renaming never run while a sync, a backup or a picture upload uses the folder ("Đang đồng bộ; thử lại sau ít
  giây."); this holds inside the app, not for a sync started by hand from a command window. `sync-folder.txt`
  cannot be written: "Không lưu được thư mục đã chọn trên máy này. Kiểm tra ổ đĩa còn chỗ trống rồi bấm lại."
- **The name**: proposed as in S5a: `laptop` when Windows reports a system battery, else `desktop`, then `-` and 6
  random hex characters (the first of the machine id when the app names the machine itself), so two machines
  never propose the same name even before Drive caught up (C2); a name already claimed in the folder takes 8, then 10
  characters. The owner may type another (trimmed, made lower case; empty → the proposed one). A name whose identity
  file another machine has in the folder: "Tên “desktop” đã có trong thư mục đồng bộ. Đặt tên khác, ví dụ
  laptop-7f3a9c."
- A machine is **settled** once it sent a bundle, received one of its own back, or left its identity file in the
  folder (the first sync or backup). Until then the page has "Tên máy này" with "Đổi tên" ("Đã đổi tên máy thành
  “…”."), the same rules; this is also the way out when both machines were given one name: another machine's file
  settles nothing. After it: "Tên máy này đã nằm trong thư mục đồng bộ nên không đổi được nữa.", since a new name
  would hide the backups made under the old one and leave a phantom machine. When the folder cannot tell
  (unreadable, or a file under this name that no key opens), renaming is not offered; changing the folder is.
- A page left open cannot change the folder by turning on again: "Máy này đã bật đồng bộ rồi. Muốn dùng thư mục
  khác thì bấm “Đổi thư mục”."

#### Changing the folder
- Only through the same choice page ("Đổi thư mục"; "Chọn thư mục" when none is chosen, for example a database
  brought to a new computer), with the same path rules, key checks and new key files as turning on. The machine
  and its name stay; nothing is copied or removed. The folder already used is accepted and changes nothing.
- **Once the machine is settled**: only a folder holding this machine's identity file (same name and id):
  else "Thư mục này không có dữ liệu đồng bộ của máy này. Chọn đúng thư mục Google Drive đang dùng; muốn chuyển
  chỗ thì chép cả thư mục đang dùng sang đó rồi chọn lại." One that no key opens: the S5a text.
- **Before that**, or when the folder in use is gone and nothing else says so: any accepted folder.
- **Before the first bundle**, settled or not: never while a picture added here is not in a bundle and the folder
  in use can still be read, since its only copy is there: "Ảnh của máy này đang nằm trong thư mục hiện tại. Bấm
  “Đồng bộ ngay” trước, rồi chép cả thư mục sang chỗ mới và chọn lại."

#### The page once sync is on
Name, folder path, "Đổi thư mục" (not in development), the lines it has today, and "Chìa khóa: " with one of:
"có ở máy này và trong thư mục đồng bộ" · "có ở máy này, chưa có trong thư mục đồng bộ (app tự chép ở lần đồng bộ
tới)" · "có trong thư mục đồng bộ, chưa có ở máy này (app tự lấy ở lần đồng bộ tới)" · "có ở máy này; chưa đọc
được thư mục đồng bộ" · "chưa có". Only generated keys count: "có ở máy
này" when the ring holds one, "trong thư mục" when every one the ring holds has its file. It writes nothing.

#### Privacy and guards
- Every button is a POST in PRIVATE mode; in PUBLIC mode the services' previews and the folder path are not
  shown. The page shows no key and no record value; a path is never in a URL or a log.
- `sync_setup` gains `--folder`; without it: the folder in use, else the first one found.
- The harness guard finds the real sync folder through `sync-folder.txt` (`config.env.prod_sync_dir`) and denies
  reading a real `PV-Chia-khoa*.txt` as it denies Credential Manager (Claude's part, not the implementer's).
- Known limits: Windows installed again with the old folder still in Drive cannot take back its old name and
  backups from the page yet; a sync folder deleted for good, with no copy anywhere, has no button yet; restoring on a new or
  empty folder is S7–S8.

## Restoring keeps hides, and works without a readable database (S7 of `docs/plans/sync-safety.md`: C4, C9)

### What the owner gets
After a restore, nothing hidden or deleted for good since the backup shows again. A restore also works when the
database is damaged or gone, or on a new computer; the app then asks the other machine by itself for what may be
missing. Built in two slices: **S7a** the current database is readable, **S7b** it is not. S8 puts all of this on a
page; until then it is the restore command, with the texts below.

"Current database" is the one being replaced; "the copy" is the backup, opened aside and caught up.

### How the owner uses it
1. **After a bad change.** On 22 December the owner restores the backup of the 20th. On the 21st the laptop hid a
   story, and its bundle file has since vanished from Drive. Before S7 the story came back PUBLIC; now it stays hidden.
2. **A damaged file.** The disk spoiled the database and the app does not open. The list shows this machine's
   backups (the app remembers its name); the owner picks the newest. The app says it could not read the current
   data and that it asks the laptop to send again what may be missing.
3. **A new computer.** Google Drive is signed in, nothing is set up. The list shows the backups of both machines; the
   owner picks one of the dead desktop. The app warns that this machine must not be in use elsewhere, and goes on
   after "yes".
4. **Another program holds the file.** The restore stops and says so; nothing changed.

### How others do it
- Cassandra: restored rows stay deleted as long as the newer delete markers are kept. Chosen, for hides too: the
  current database is where the newer hides and deletes are still known.
- Syncthing: a peer that sees a database was reset sends its whole index again. Chosen in a smaller form: ask from
  the last bundle known, not for everything.
- Rejected: locking PUBLIC mode until the answer (owner, 2026-12-21); taking a record missing from the current
  database for a deleted one (an empty new database would delete everything).

### The state of the current database
| State | When | What happens |
|:---|:---|:---|
| Readable | it opens (WAL included), passes the integrity check, can be brought to this app's version in a temporary copy, and holds this machine | carry over (S7a) |
| In use | Windows refuses the file, or SQLite says it is locked; also any read error not known to mean damage | refused, nothing changed |
| Damaged | empty or not a database, the integrity check or the update fails, or Windows reports a damaged disk area or file | ask (S7b) |
| None | no file, no machine in it, or another machine than the backup's that never sent a bundle nor received one of its own back | ask (S7b) |

- It is only read through a temporary copy, never opened in place; a restore still moves it aside, never deletes it.
- A machine turned on that never sent anything counts as none, so turning sync on first on a new computer is no
  dead end. In every other case another machine's backup stays refused, as today.
- Readable, but the backup has another machine id under the same name: nothing is carried over, the app asks.

### Carrying over (S7a)
After the copy has caught up (own bundles, the other machine's files, `--give-up` included), in one transaction,
before it replaces the current database. Hides only grow; nothing is ever made more visible.
1. **What missing bundles of the other machine did.** Each bundle the current database received and the copy cannot
   (its file is gone or unreadable) becomes a `SeenBundle` of the copy; one the copy received but has not applied keeps
   its waiting receipt. It holds a hide for every record it changed, or left in an open conflict, that is hidden, or
   gone, in the current database; of several such bundles that touched one record, only the newest holds its hide, or
   the older one, applied late, would clash with the newer. The row is kept even with no hide, over a next restore
   too. So the hide is enforced like any hide read ahead, also for a record not here yet; the next sync shows the
   missing bundle with its "nhờ gửi lại" button; the resend settles it without a false conflict. A bundle given up in
   the current database is left out: the one that gave it up holds its hides.
2. **Saved hides.** Every hide still saved in the current database (`SeenBundle`, `ReceivedBundle`) goes to the same
   number in the copy, NSFW winning. Where the copy has already applied that bundle, only the hides it had
   inherited, or kept for a record not here, go over.
3. **Other hides** (made here and not sent, or in own bundles given up). A record less hidden in the copy than in the
   current database (effective sensitivity, NSFW, an image's private flag) is hidden as a local change (new rev,
   outbox change), so the other machine gets it too. A hide in the copy that only waits (a waiting bundle, an open
   conflict) does not count as hidden when the one in the current database was final (Slice 9). Not when the copy's
   version was made on top of the hidden one, and also of the version that hides in an open conflict of the current
   database, when there is one: someone who saw every hide unhid it since. Records of rule 1 are left to the resend, here and in rule 4, except a delete of a type with no
   private flag (a link between two people, a tag): no hide can cover it, so rule 4 deletes it again.
4. **Other deletes for good.** A record in the copy, gone from the current database, whose version in the copy the
   current database knew, is deleted again as a local change with the same tombstone rev. Only when everything
   that delete would remove is likewise known and gone there; otherwise, or when a rule protects it, the record is
   kept and hidden (a type with no private flag just stays). The trash is not a delete: it is not carried over.
   What an own bundle still holds, at that very version, in an open conflict of the copy is not carried twice, here and in
   rules 1 and 3: the conflict hides the record until it settles. Only when that held version itself hides as
   much, or is the delete; and only for a type that can be hidden (rule 4 deletes the others again).
5. **An open request** to the other machine is kept, from the lower number, and sent again, unless the copy already has
   it open from the same or a lower number and sent.
6. **Image keys** the current database holds and the copy does not are added; a different one is never replaced.
   Modules do this through a hook in `sync/hooks.py`; its failure stops the restore with nothing changed.
7. **Records the copy does not have** may still arrive, as they were before their hide or delete: from a missing bundle, an
   open conflict, or the other machine. So every record hidden, or known and gone, in the current database, and
   every absent one that a version in an open conflict there hides or deletes, keeps a hide in the copy, unless the copy
   knows it as gone too. It waits, whatever the reason the record is missing, with the first of: the newest bundle of rule 1 that
   touched it; the bundle of its open conflict in the copy; the last own number given up; the newest bundle known of the other
   machine. With no bundle of another machine at all, nobody can send it: nothing is kept. It acts when the record
   arrives (as a saved hide of an entry not here, Slice 9). A type with no private flag cannot be hidden: when
   it was deleted here, its delete goes into the copy instead, based on the newest version of it from the other
   machine, so that version, arriving late, is already out of date.

Decisions (owner, 2026-12-22): the spec, and rule 4: a restore does not bring back what was deleted for good; taking
one record back is S9, "Lấy lại bản cũ".

### Without a readable database (S7b)
- **The machine**: the app keeps this machine's name in one line, `machine-name.txt`, in the data dir (written after
  each backup, replaced whole as `sync-folder.txt` is). With it, only that machine's backups are listed and
  accepted. Without it, or when it holds no valid name, those of every machine are, by machine name, newest first; so
  too when the current database is of a machine that never sent anything. A restore writes it as well.
- **The folder**: the one in use, else `--folder`, else the first Google Drive folder found that holds backups (one in use
  that is gone, a moved Drive letter, counts as none; one that cannot be read is the folder error). The rules for a
  chosen folder hold (S5b). It is kept, with the keys in the ring, only after "yes". A folder in use and still there is
  never changed here.
- The copy must match its machine's identity file in `PV-Sync`; every other check stays as today.
- **Asking**: for each other machine of which a bundle is known (in the folder or in the copy), an open request from
  the last bundle the caught-up copy received from it (at least 1). Asking from a bundle already here makes the
  other machine always answer, even when nothing is missing, so the request always ends; the cost is one small
  bundle each way. The first push carries it; the answer closes it (Slice 8). No other machine: no request.
- Own bundles that no file shows are not known: fresh numbers and their declaration (above) cover them.

### What the owner reads
Before "yes", one line each, always the same words, never a count or a name of a record:
- `Khôi phục bản ngày 2026-12-20 08:15:00 của máy “desktop-7f3a9c”.`
- readable: `Mục đã ẩn sau bản này vẫn ẩn. Mục đã xóa hẳn vẫn bị xóa; mục nào app không chắc thì trở lại ở chế độ
  riêng tư.`
- damaged: `Không đọc được dữ liệu hiện tại của máy này. Thay đổi chưa kịp đồng bộ sẽ mất.`
- damaged or none, with another machine: `App sẽ nhờ máy “laptop-52c1d8” gửi lại phần có thể thiếu. Cho đến lúc đó,
  mục mới ẩn hay mới xóa gần đây có thể đang hiện.` (several: `các máy “a”, “b”`)
- this computer does not know its machine: `Chỉ tiếp tục nếu máy “desktop-7f3a9c” không còn dùng ở máy tính khác:
  hai máy cùng tên sẽ làm hỏng đồng bộ.`
- a file is there: `Dữ liệu hiện tại được cất trong thư mục dữ liệu (tên có before-restore), không bị xóa.`
- `Gõ yes để tiếp tục.`

Refusals, nothing changed:
- in use: `Dữ liệu của máy này đang bị chương trình khác giữ hoặc tạm thời không đọc được. Tắt Personal Vault, hoặc
  khởi động lại máy, rồi thử lại.`
- the disk is full: `Ổ đĩa không đủ chỗ để khôi phục. Dọn bớt ổ đĩa rồi thử lại.`
- no backup: `Chưa thấy bản sao lưu nào trong thư mục đồng bộ. Đợi Google Drive tải xong rồi thử lại.`
- no folder: `Chưa thấy thư mục đồng bộ. Mở Google Drive rồi thử lại, hoặc thêm --folder và đường dẫn thư mục.`
- `--folder` names another folder than the one in use: `Máy này đang dùng thư mục đồng bộ khác. Bỏ --folder rồi thử
  lại.`
- no identity file: `Chưa thấy file nhận diện của máy này trong thư mục đồng bộ. Đợi Google Drive tải xong rồi thử lại.`
- carrying over failed: `Chưa giữ lại được các mục đã ẩn hay đã xóa từ dữ liệu hiện tại nên chưa khôi phục. Thử lại;
  nếu vẫn vậy, chọn bản sao lưu mới hơn.`

On the sync page, for an open request with no problem line of its own: `đã nhờ laptop-52c1d8 gửi lại từ gói 41; chờ
laptop-52c1d8 đồng bộ. Đến lúc đó, mục mới ẩn hay mới xóa ở máy đó có thể còn hiện ở đây.`

### Privacy
- The command prints no count, id or name of a record, log lines included: the terminal knows no mode. Nothing in a
  restore opens the current database in place, background work included. The page lines are admin,
  PRIVATE mode only. PUBLIC mode has no new read.
- The current database is read through the internal scope. Its temporary copy lies in the data dir under a prefix
  that is already cleaned up; logs carry machine names, numbers and error types.
- `machine-name.txt` holds the machine name only.

### Tests (written first)
- States: each row of the table (WAL kept, garbage file, failed integrity check, older version updated in the copy,
  locked file, unknown read error, no file, no machine, never sent, another machine); a refusal touches no file.
- Rule 1: a hide, and a delete, of the other machine whose file vanished after it was applied: hidden after the
  restore, also when the record is not in the copy; the page asks; after the resend both machines are equal, with
  no conflict.
- Rule 2: hides waiting, read ahead, inherited, and kept for an absent record; NSFW over PRIVATE.
- Rule 3: every combination of here × there (PUBLIC, PRIVATE by default, PRIVATE, NSFW) for an entry, and an image:
  never less hidden than either; an unsent hide reaches the other machine; an older hide does not undo a later unhide.
- Rule 4: an unsent delete is deleted again and reaches the other machine; a child moved elsewhere since is not lost
  (the record is kept, hidden); a version the current database never saw stays, hidden; an empty current database
  deletes nothing; a trashed record comes back out of the trash.
- Rules 5 and 6; a failing hook changes nothing.
- S7b, end to end with the test laptop: damaged, none, a new computer. The first push carries the request; the
  laptop's hide whose file is gone is back after its answer; the request closes, also when nothing was missing. No
  other machine: no request. The name file: written, used, missing, invalid. The folder: in use, given, found,
  refused, kept only after success.
- Every text above; no record name or count in any output; the canary stays green.

### Known limits
- Damaged or none: a hide made here and never sent is lost with the data it was in (about 15 minutes, estimate).
- A hide carried by rule 3 can meet a later version on the other machine: one conflict, hidden on both. So can a delete
  made again of a type with no private flag; the record stays deleted here meanwhile.
- A hide made here and never sent, of a record a missing bundle also touched, reaches the other machine only after that
  bundle or its resend arrived; a delete made here then becomes a hide.
- A version made here between a late bundle and a hide, or two restores with files coming back in between, can leave one
  conflict or one hide too many; the record is hidden meanwhile.
- A type with no private flag, deleted by the other machine in a missing bundle, shows again when only an older
  bundle of it comes back, until the later one or the resend.
- An entry already PRIVATE by its module default gets no pin from rule 3 (as in Slice 9).
- Restoring when `PV-Sync` itself is gone for good has no way yet (S8).
