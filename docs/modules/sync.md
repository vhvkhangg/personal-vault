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
| An entry (`vault.entry`, any kind) | The entry, its module row (story, film, person, account…), names, tag links, a person's relationships with the owner, follow decisions, and the links it holds in a column (`Account.holder`, `Film.adapted_from`) | `Entry.rev` (exists) |
| A credit (`people.credit`) | The link row | new `rev` |
| A tag group, a tag (`vault.taggroup`, `vault.tag`) | The row | new `rev` |
| A platform (`people.platform`) | The row | new `rev` |
| A finance category, a ledger entry, a wallet check, a budget, a repeat, one of its due days, a bank mail (`finance.category`, `finance.ledgerentry`, `finance.walletcheck`, `finance.budget`, `finance.recurring`, `finance.recurringturn`, `finance.bankmail`) | The row | its own `rev` (`finance.md`, `budgets-repeats-mail.md`) |
| A reference row (`vault.country`, `vault.language`, `vault.currency`) | The owner's edits: names, "thường dùng" | new `rev` |

- **Links get their own `rev`** (a change from Phase 4, owner 2026-11-30): a
  credit write no longer gives the person and the work a new rev. Otherwise adding a
  credit on one machine and editing the person on the other would look like a conflict on
  the person, although they changed different things. `vault.bump_rev` goes away.
- **Child rows** (names, tag links, relationships, decisions) have no rev: they travel with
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
  record the change; the tag, platform, credit and reference services call
  them instead of `save()` and `delete()`. A save that changes nothing records nothing.
- A change whose result depends on nothing but the version before it (the mark "không trùng" of a ledger entry; the row kept when its duplicate is deleted) computes its rev from that version's rev
  (`shared.ids.next_rev`): done on both machines before they synced, it is one version, not a conflict between equal rows. The name given to
  it says everything else the change depends on, such as the id of the deleted row; without that, two different changes would pass for one. Every other write takes a new id.
- Deletes: `record_tombstone(entity, id, base_rev)` before the row goes:
  `purge_entry`, `empty_trash` (one tombstone per entry: it collects the ids first),
  `delete_tag`, `delete_group`, `remove_credit`. Rows that go with
  them by cascade (an entry's children and links, a tag's links) get no tombstone of
  their own: the receiving machine deletes them the same way.
- Trash and restore are ordinary changes (`deleted_at`), not tombstones.

### The first changes (a data migration, owner approved)
- Every existing entry gets one `upsert` change (`base_rev` empty, its current `rev`).
- Records that get a `rev` now: rows the owner made (tags and groups not in the seed,
  added platforms, credits) get a new random rev and one `upsert` change.
- **Seeded rows** (the fixed-id tags, groups and platforms, and the reference rows from
  `reference_data.json`) are the same on both machines: they get one fixed rev, the
  same everywhere, and no change. An owner's edit of a seeded row after today syncs
  normally; one made before today is not carried (owner 2026-11-30).
- Reversible: going back removes the changes and the new `rev` columns.

### Privacy
- A change holds ids, revs and the record type, never a title or any field value; it is
  written in the same transaction as the record, whatever the mode.
- No endpoint lists changes. Admin shows them read-only; without the PIN every change that touches an
  NSFW entry is left out (Pages without the PIN).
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
- Links: a credit write records the link, not its ends; the ends' revs do
  not move.
- `empty_trash`: one tombstone per entry.
- The data migration: forward (one change per entry and per owner-made row; seeded rows
  with the fixed rev, no change) and back.
- Admin list read-only; without the PIN by the rule of Pages without the PIN.

### Deferred
- Machine name and the bundle format (slice 2); sending, `sent_at` and pruning sent
  changes (slice 3); applying and conflicts (slice 4).

Decisions (owner, 2026-11-30): the outbox in `vault`, ids and revs only; one change per
write in the writer's transaction; links (credits) get their own rev and no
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

### What a bundle holds (format version 1)
A bundle is one file, `<machine>-<sequence>.age` with the sequence in 6 digits
(`desktop-000042.age`, so a sort by name is the order; slice 3 writes it), made of:
an age file (`age-encryption.org/v1`) sealed to the sync key's own X25519 pair, holding `gzip` of UTF-8 JSON:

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
  account…), and its children (names, tag links, follow decisions). Another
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
  next sync tries again. Once its own file is there, that file must open before anything is sealed.
- `make_bundle(changes, *, machine, sequence) -> bytes` and `read_bundle(data) -> Bundle`
  (format, version and schema checked; a wrong key or a damaged file is one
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
- A wrong key, a damaged file, an unknown format or version, a newer schema:
  one fixed error each, nothing applied.
- No plain text: the bundle bytes contain no record value (the canary marker) and start
  with the age header.
- Every test seals with the real age (`shared/sealing.py`): it takes milliseconds.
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
- They run with or without the PIN (owner, 2026-12-23).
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
- Admin button and command through the services.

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

- A record with an open conflict stays untouched by later items too, whatever they carry, with one exception, the NSFW mark
  (next section). Nothing else here is ever changed without a new rev.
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
Only a holder of the sync key can open a bundle or make one that opens, but a
bundle is still checked before anything is written:
- the entity, module and child labels must be synced models of this app; columns must be
  that model's columns (a newer app is already refused by schema; a column missing
  because the sender is older takes the field's default);
- every value goes through its field's own parser and validation (`clean_fields`:
  types, lengths, choices);
- a value that does not fit refuses the whole bundle (above), never a part of it.

### Held back with a conflict
- A rule the database enforces (a unique name: two tags of the same name in one group
  made offline on both machines; a person once per role in a work…) that the incoming record
  would break here: a conflict ("trùng với một bản ghi ở máy này"), never a silent merge.
- An item that points at a record this machine does not have after the bundle (held as a
  conflict, or never received): a conflict ("thiếu bản ghi liên kết"), so no bundle
  half-applies. It is tried again when the record it needs arrives or is resolved.

### An NSFW mark does not wait (owner, 2026-12-24; replaces "a field like any other" of 2026-12-22 for conflicts)
*Example.* The desktop marks a story NSFW and adds a picture and a tag "Mèo". The laptop edited the same story before it synced. After its sync the story is a
conflict, and it is NSFW on the laptop from then on, so the story and the picture are hidden without the PIN. The laptop's own edit is kept, and the owner still chooses a version.
- When a bundle brings a version of an entry marked NSFW (anything but a plain "no" counts), the entry is here without the mark and that version cannot apply, whatever the
  conflict, the entry here gets the mark and nothing else, with no new rev: a choice made on the other machine meanwhile must still apply here.
  The same when this machine already has that very version (its rev) without the mark, and when a bundle writes an earlier, unmarked version while a marked one still waits.
- Since the rev stays, a page that was open before is told apart by the mark too: the entry's form and the conflict page then answer with their stale text and write nothing.
- "Giữ bản máy này" keeps this machine's version with the mark, as the page shows it; "Lấy bản máy kia" gives theirs.
- Only when a bundle is applied, not when a held record is tried again: a mark the owner takes off here stays off until the other machine sends that entry marked again.
  After a restore an own version may keep the conflict's place while a marked one of the other machine comes: that waiting version gets the mark too, on the same rev, unless it was made after
  that very marked version (then the owner took the mark off on purpose).
- Tags and tag groups: `vault.md` → Privacy. A name the other machine gave shows without the PIN only once an entry shown there uses it, so a conflict that brings a version of a tag or
  a group in no such use needs the PIN too, whether or not it is here.
- Rejected: holding back everything that names the entry until the choice. The other machine's delete, a restore, or one tag on two waiting stories each broke it.
- Known limit: a restored older backup shows an entry as it was then until the bundle with the mark is there, and what was added to it since shows too.
- Known limit (rare, seen in a test): after a restore, two own bundles with edits of one entry, the first waiting for something; meanwhile the other machine's bundles bring that
  entry marked. The second own bundle, without the mark, then takes it off here until the other machine settles its side. Telling that from an own bundle that takes the mark off on
  purpose would need a record of where a mark came from. Also: a tag of the other machine that this one sent back after a restore counts as named here.
- Known limit (rare, inferred by Codex; hides too much, never too little): an entry marked on the other machine, the mark then given up by a choice, a later edit here, and a restore of a backup from before all that:
  the entry can end marked here and not there. Taking the mark off here settles it.

### A delete says what it took (C1 of `docs/plans/sync-safety.md`; owner, 2026-12-21)
A delete takes other records with it (an entry's images, a person's credits). One the
deleting machine never saw must not vanish in silence.
- A tombstone lists the records its delete took on its machine: ids and the revs known there,
  never a value. The list is made before the delete, kept with the outbox row (and with
  `sync.Tombstone` for a received delete), and travels with every tombstone (format version 3).
- Before a received delete is applied, what it would delete **here** is compared. A record the list does
  not hold at its rev here is new here (added or edited on this machine): the delete is held for the
  owner ("máy kia đã xóa, máy này có thêm thứ gắn với nó") and nothing is deleted.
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
  The same holds for whatever a delete takes with it (a category's budgets, a story's credits, 2026-12-28): the other machine
  never saw the delete, so it does not send them back, and they are missing here until their next edit there. It takes a lost
  bundle, a delete in it and that delete undone, all three.

### Model (in `sync`, not synced)
| Model | Fields | Notes |
|:---|:---|:---|
| `Conflict` | `entity`, `entity_id`, `kind` (both edited, deleted here, deleted there, deleted there with something new here, never here, clash, missing link), `machine`, `sequence`, `local_rev`, `incoming` (base, rev, operation, record as JSON), `detected_at`, `closed_at`, `closed_how` | One open per record (unique while open) |
| `Tombstone` | `entity`, `entity_id`, `rev`, `deleted_at`, `took` (what went with it: ids and revs) | The latest per record |

### Automatic sync
At app start and every 15 minutes while the app runs: one background
thread in the real app process (the start script), never in development or tests,
calling the same `sync_now`; a failed run is a problem in admin, never a crash.

### Pages without the PIN (owner, 2026-12-23)
One rule in the selectors (`_apart_from_nsfw`, `vault.records_apart_from_nsfw`) for the outbox page and the conflicts, fail closed.
- **Hộp thư đi** leaves out a change when its record is an NSFW entry, belongs or links to one, or is gone.
- **Xung đột** lists, opens and settles only conflicts that touch no NSFW entry. Hidden: this machine's or the incoming
  version is an NSFW entry, belongs or links to one, names an entry unknown here or a tag or group hidden here (one not here at all reads "(chưa có ở máy này)", never its id), or has the
  unique key of a hidden record (account id, tag name in its group, "Chính tôi"); a delete that would remove a hidden record or
  empty its link; a record that is on neither machine or cannot be read. A hidden id is 404.
- The stored place of a credit or a collection item ("Thứ tự") shows only as "(khác nhau)" when the versions differ, never as a number.
- When a hidden one is open, the list and Máy này say "Có xung đột cần PIN để xem.", no number.
- **Máy này** works fully; without the PIN its texts count no records ("Có thay đổi chưa gửi." / "Đã gửi hết.", pictures alike:
  `media.md`), and the number of open conflicts is of those shown.
- With the PIN: everything, as before.

### Privacy
- `Conflict.incoming` holds a record's content (PRIVATE ones too), like the database
  itself; it is read only through mode-aware selectors and shown only in admin.
- Applied records follow their own NSFW mark at once (a record marked on the
  other machine is hidden here after apply); search rows are rebuilt from them.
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
  (canary); so does a conflict that touches one.
- Automatic sync: the timer calls `sync_now` (a fake clock and timer); a failure is kept
  as a problem.

### Deferred
- Resolving conflicts (slice 5); backups (slice 6); clearing old bundles
  and sent outbox rows (keeping each record's latest tombstone); changing the passphrase
  once bundles exist.
- Known limits: one sync at a time per process (a second one does nothing); a sync
  from the command while the app syncs may report a folder problem once, never losing
  data. The first full sync is one large bundle applied in one transaction.

Decisions (owner, 2026-12-01): applying and the conflict queue are slice 4, resolving
conflicts slice 5 (keep this machine's version or take the other's, for the whole record;
per field since 2026-12-25), backups slice 6, the real run slice 8; automatic sync at start
and every 15 minutes in the real app process, never in development or tests; the queue
keeps the other machine's version in the database until resolved; the second machine
starts empty (records made separately on both before the first sync would become
duplicates); a conflict is resolved on one machine only (admin says so).

## Slice 5 — Resolving conflicts in admin

### What the owner gets
The conflict page (admin) gets two buttons: **"Giữ bản máy này"** and
**"Lấy bản máy kia"**, for the whole record, and since 2026-12-25 a choice per field (Choosing per field, below). The choice is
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
- The result is exactly the version chosen, its NSFW and Riêng tư marks included (owner, 2026-12-22). A stored version
  this app no longer reads cannot be taken; this machine's can still be kept.
- What a delete took with it travels again when the record comes back: a delete
  cascades on the machine that made it with no change of its own (credits
  deleted, an account's holder or a film's source set to null, an entry's
  child rows such as its tag links). So when a record deleted on the other machine is
  brought back (kept here, or taken there and applied here or waiting here as a
  conflict of its own because this machine edited it again), this machine sends again,
  in the same transaction, every record its delete changed that way: one deleted with it
  as new (`base_rev` none: the other machine has neither it nor a tombstone for it), one only
  changed with a new rev from the one both share. This is the one outbox write apply
  makes. Known limit: a record that went along, was also deleted there by itself and is kept here in an answer not
  sent yet, is asked about once more.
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
out: the primary key, `rev`, an entry's `kind`, `normalized`, `sha256`, `key` and a child row's
link to its own entry. Values: a choice's label, "Có"/"Không", "—" when empty, a moment
as "18/12/2026 09:30" (local time) and a date as "18/12/2026", a link to an entry as its
primary name ("(chưa có ở máy này)" when missing here), another link as the target's
first of `name`, `name_vi`, `code` (a currency or a country reads its Vietnamese name), else
the id. A
child row reads "Tên: Mèo · Tên chính: Có"; rows are joined by " | ".
An amount reads as money with its currency ("1500.00 USD"), as its module registers it (with S9a).

### Messages
| Case | Text |
|:-|:-|
| Any other refusal | Chưa giải quyết được xung đột này. |
| Not found (or hidden) | Không tìm thấy xung đột này. |
| Stale page | Bản ghi vừa thay đổi hoặc xung đột đã đóng. Xem lại rồi chọn lại. |
| Link not here yet | Chưa lấy được bản máy kia: thiếu một bản ghi mà nó liên kết tới. Chờ bản ghi đó đồng bộ về rồi chọn lại. |
| Delete here not sent | Chưa lấy được bản máy kia: máy này vừa xóa bản ghi và chưa gửi đi. Đồng bộ trước rồi chọn lại. |
| Links a record deleted here | Chưa lấy được bản máy kia: nó liên kết tới một bản ghi đã xóa ở máy này. Chọn “Giữ bản máy này” để xóa nó ở máy kia. |
| Clash or protected link | Chưa lấy được bản máy kia: nó trùng hoặc vướng một bản ghi ở máy này. Sửa hoặc xóa bản ghi đó trước (đang ở trong Thùng rác thì xóa hẳn ở đó), hoặc chọn “Giữ bản máy này”. |
| Stored version not readable | Bản máy kia có dữ liệu mà app này không nhận, nên chỉ giữ được bản máy này. |

### Code
- `sync.services.resolve`: `keep_here(conflict_id, *, mode, seen, now)` and
  `take_there(conflict_id, *, mode, seen, now)` (two functions, no flag); the
  conflict is found by mode (`ConflictNotFound` for a hidden one); domain errors with fixed texts.
- `vault.replica` gains the pieces it needs (a new rev on a record kept here, the other
  version written, links cut to records deleted here, the records a delete changed by its cascade) and the import-linter allow-list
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
- A conflict that touches no NSFW entry is settled without the PIN; any other is not found without it.
- Messages and logs carry ids, kinds and fixed texts only; the confirmation page shows
  the record's id and the conflict's kind. The views and services that hold both
  versions hide their locals from error reports.
- The result is a normal record here: its own NSFW mark decides what PUBLIC mode sees;
  search rows are rebuilt for every entry touched (a tag's entries for a tag).

### Tests (written first)
- Each kind × each choice (table above): the record here, the outbox change (base =
  incoming rev, the earlier unsent changes marked sent), the conflict closed.
- With the test laptop: the pushed bundle carries one item for the record (base = the
  incoming rev, the new rev, the result); the laptop's answer based on that rev applies
  here; the laptop resolving the same conflict too makes one new conflict.
- "Lấy bản máy kia" refused for a missing link and a clash: nothing changes.
- Either choice gives exactly that version on both machines: every pair of states (PUBLIC, PRIVATE, NSFW) × each choice.
- A record brought back sends what its delete took (credit, account
  holder), both when kept here and when the other machine's resolution applies here; a
  tag link to a tag deleted here is cut on take; a credit whose person was deleted here
  cannot be taken; a protected delete cannot be taken; a stored version this app no
  longer reads.
- Stale revs refused; a closed conflict cannot be resolved again.
- PUBLIC mode: each rule of Pages without the PIN, list, detail and both choices; the canary stays green.
- A clash held back applies by itself once the local record is renamed.
- `record_resolution` is listed as a recorder in the outbox completeness test; the
  resolve tests check every change it writes.

### Deferred
- Resolving many conflicts at once.
- Closed conflicts keep the other machine's version until old bundles and sent outbox rows
  are cleared (a later slice), which clears both.

Decisions (owner, 2026-12-02): the spec as written; a choice that deletes is permanent on both machines after a
confirmation page; a record held for a clash is retried by itself; no bulk resolution yet; closed conflicts keep the
other machine's version until the cleanup slice. Resolving no longer keeps a hide (owner, 2026-12-22).

### Choosing per field (owner, 2026-12-22, 2026-12-24, 2026-12-25)
**How the owner uses it.** *Both machines edited the story "Mèo": 8 points and a new review on the laptop, a tag "Hay" on the desktop.* On the desktop the page shows
both versions; each row that differs has this machine's side chosen already. The owner picks the laptop's side for "Điểm" and "Nhận xét", then "Lưu lựa chọn": the story has all three.

**The page**, when both machines have the record (deleted or never here on one side: the two buttons only, as before):
- Each row that differs has two round buttons, one in each machine's cell. Chosen already: this machine's side; for "NSFW" the side that says "Có".
- Above the table: "Mỗi chỗ khác nhau đã chọn sẵn bản của máy này. Đổi chỗ nào bạn muốn rồi bấm “Lưu lựa chọn”.", and with an "NSFW" row that differs also "Riêng dấu NSFW chọn sẵn “Có”."
- Buttons, in this order: "Lưu lựa chọn", then "Giữ bản máy này" and "Lấy bản máy kia" for the whole record, which take no notice of the round buttons.
- "Sửa lần cuối" is never asked: a mixed version gets the moment of the choice. When nothing else differs there is no "Lưu lựa chọn", and the page says "Hai bản chỉ khác thời điểm sửa. Bấm “Giữ bản máy này” để
  đóng xung đột."
- Two lists with the same rows in another order differ where the order says something, as on the page of a backup (two follow decisions of one day: the later one counts).
- **A list is one choice** (names, tags, a person's relationships, follow decisions), an empty one too, and so are **fields that say something only together**; the first of those rows that differ has the buttons, the next ones
  stand right under it with "(chọn cùng “Số tiền”)" after their name:

| Record | One choice |
|:-|:-|
| Person | year, month and day of birth |
| Account | platform, handle, ID, link |
| Place | street, ward, province, country · latitude, longitude |
| Wallet | currency, opening balance, first day |
| Ledger entry | kind, wallet, amount, category, the other wallet, the amount it received, the mark “không trùng” |
| Credit | role, character |
| Article | link, site |

**The rule.** One transaction, with the stale-page check of the two buttons:
- Nothing chosen from the other machine = "Giữ bản máy này"; everything chosen from it = "Lấy bản máy kia", so exactly one machine's version, with today's texts.
- Anything else is a **mixed version**, which neither machine had: the other machine's record with the fields chosen here put in, written and sent like "Lấy bản máy kia" (a new rev based on the incoming rev,
  links to deleted records cut, the search index) and closed as "chọn từng trường". A hidden helper column goes with the field it is made from (a name's search form).
- **The module's own rules decide on a mixed version** before it is written, with the functions its services use: at most one tag of a "chỉ chọn một" group on an entry; such a mark on a group whose entries have two;
  a wallet's first day after its first ledger entry; a ledger entry's wallets, date and amounts; a category's parent; an RSS address already there; "Chính tôi" without relationships. Everything else is refused by the database, as for the two buttons.
- **A mixed version whose NSFW mark is not the one here** does what marking does by hand ([collection.md](collection.md)): the entry leaves the collections of the other kind, and a collection that still has items, one in the trash here too, is refused
  ("Chưa lưu được: Lấy hết các mục ra trước khi đổi dấu NSFW của bộ sưu tập."). Else its items would show nowhere.
- The form must say a side for every choice the page offered and no other, or it is a stale page.
- After a refusal other than a stale page, the page shows the owner's choices again, not the first ones: the address then names the fields chosen from the other machine, never a value.
  Above the table it then says only "Đây là các lựa chọn vừa rồi của bạn. Đổi chỗ cần sửa rồi bấm “Lưu lựa chọn”."

| Case | Text |
|:-|:-|
| Saved | Đã lưu lựa chọn. (then what the mark did: "Đã lấy mục này khỏi 2 bộ sưu tập.") |
| A module's rule | Chưa lưu được: + the module's own text, e.g. "Chưa lưu được: Ngày giao dịch không được trước ngày bắt đầu của ví. Muốn ghi sớm hơn thì sửa ngày bắt đầu của ví." |
| A link not here, a clash, data this app does not read | the texts of "Lấy bản máy kia" (Messages) |

**Privacy.** As for the two buttons: without the PIN only a conflict that touches no NSFW entry can be opened or settled; a hidden id is 404. The checks run in the mode of the request, so a refusal tells nothing of what is hidden.
A page made with the PIN saves nothing by field after the PIN ended: the PIN page opens and leads back to the conflict ([privacy.md](../privacy.md) → Django admin).
The form and the address hold names of fields and "here" / "there", never a value.

Left as they are: a link to something in the trash, a ward merged since, a film without episodes that gets some. Nothing is lost: a link to something in the trash is kept and shows again once that is restored.

Rejected: a base version to choose by itself what only one machine changed (no old version is kept); a choice per tag or per name (the owner: a list is one whole).

## Slice 6 — Backups and restore

### What the owner gets
Each machine copies its whole database with every push and at least once a day, sealed with
the sync key, into
`PV-Backup\` next to `PV-Sync\` in the Google Drive folder, and keeps 14 days and 12
months of copies. Admin shows the last backup and any problem, with a "Sao lưu ngay"
button. After a disk failure or a bad change, `scripts\restore.cmd` puts a chosen
backup back and brings back this machine's own later work from its bundles before it
finishes (Catching up after a restore, below), so at most the changes not yet pushed are lost (about 15
minutes, estimate).

### A backup
1. `VACUUM INTO` a temporary file in the data dir (a consistent copy while the app
   runs), then `PRAGMA integrity_check` on the copy; not "ok": stop with a problem.
2. gzip, seal with the sync key, open the sealed bytes again in memory and compare them with the
   copy (a difference: no file is written), then write
   `PV-Backup\<machine>-<YYYYMMDD>-<HHMMSS>.bak.age` (local time) the slice 3 way:
   temporary name, then rename, never replacing a file. Delete the temporary copy.
3. Check the new file: read it back and compare it with the sealed bytes, byte for byte.
   Only then record it (`Machine.last_backup_at`, its file name) and prune. A
   file that fails this check is deleted (it is this machine's own, just written).
- Content: the database file as it is (every table, sessions and sync bookkeeping
  included). The pictures are not in it ([media.md](media.md) → Pictures kept
  on each machine). The timer lets each module registered in `sync/hooks.py` act after its sync and backup check.
- **With every push** (2026-12-21; a transactional outbox): a push with something to send seals
  bundle N, then records the push and keeps the sealed bundle in the database in one transaction
  (`OutgoingBundle`), then makes a backup, then writes that bundle to `PV-Sync` and forgets it.
  So the newest backup is this machine exactly as it was after bundle N, with its open conflicts,
  and choices, and it holds the bundle itself; a restore from it replays nothing of its own.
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
  restored in between and pushed its own N) is refused: what came after it would be lost in silence. It
  says to choose a newer copy.
- When the other machine had applied our bundle and edited a record of it since, and we send that
  bundle's records again, the edit there descends from the version sent: it is old there and
  skipped, with no conflict (see "Each record's history"). Nothing is lost.
- Known limit: a manual backup made after N was written but before Drive uploaded it, then the
  disk lost: N is missing for the other machine, which asks for it as for any gap.
- When otherwise: the automatic timer (real app only), at each tick after `sync_now`, and "Đồng bộ ngay" make one if
  this machine has none dated today (local date) or the last try left a problem; a failed sync does not stop it. Also
  "Sao lưu ngay" in admin and `manage.py backup_now`. One backup at a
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
An old file that cannot be removed is logged and tried again after the next backup: the new one is good.
`PV-Backup` is the only place the app deletes files; `PV-Sync` stays append-only.

### Restore (`scripts\restore.cmd`, the owner only)
A command run with the app stopped, with the real settings (like `start.cmd`); Claude
and Codex never run it (the guard hook refuses it).
- `restore_backup --list`: this machine's backups, newest first, with date and size.
- Before restoring, wait until Google Drive shows `PV-Sync` fully synced (owner guide → 6): a
  new computer that pushes before every own bundle has downloaded could reuse a number.
- `restore_backup <file name>`: refuses while the app or another restore runs,
  when this machine's later bundles are missing or unreadable (see below), when the
  file is another machine's, when it does not open with this machine's keys, fails the
  integrity check, when a later bundle of this machine was made by a newer app (it is readable after an update, so it is never offered as lost: "Có gói đồng bộ do phiên bản app
  mới hơn tạo; hãy cập nhật app trước."), or has migrations this app does not know, of any app (a newer app; whoever
  removes an app or a migration one day must keep its name known here, or older backups no longer open); each with a
  fixed message and nothing changed. Otherwise it unseals the backup into a temporary
  folder and catches up there from this machine's later bundles (below), then shows the
  backup's date and asks for "yes", then:
  1. moves `vault.sqlite3` and its `-journal`/`-wal`/`-shm` files to
     `vault.sqlite3.before-restore-<YYYYMMDD-HHMMSS>` (+ suffixes) in the data dir,
     never deleting them; a file Windows keeps open makes it stop before anything moves;
  2. writes the caught-up copy as `vault.sqlite3` (temporary name, then rename);
  3. clears its sessions (the owner signs in again).
  Plain copies of the database exist only in temporary folders in the data dir, named by
  the app's own three prefixes (`pv-backup-`, `pv-restore-`, `pv-identity-`, matched exactly;
  nothing else is ever removed); each backup or restore first removes those not changed for
  an hour (left by a crash; one in use is newer). One program at a time uses the data: see Restore from the app (S8).
  An older backup is migrated when the app starts, as usual.
- A new computer, or a database that is gone or damaged: see the next heading.

### Restore without the old database (N4a, C9 of `docs/plans/sync-safety.md`)
A restore must work exactly when the database is gone, so it does not need sync to be set up first.
- The live file is in one of four states: **known** (its machine row can be read: everything as above, also
  when other parts are damaged), **none** (no file, or no machine row), **damaged** (not a database, or malformed),
  **locked** (another program holds it: stop and say so; a locked file is never called damaged).
- With none or damaged: the folder is the kept one, else the first Google Drive folder found that holds a backup,
  or the one named with `--folder` (then kept); the key comes from its file there; `--list` shows the backups of every machine; the chosen file
  names the machine, checked against the owner inside it and its identity file in `PV-Sync`.
- A kept folder that is gone or cannot be read stops the command, which names `--folder`: Google Drive may only not be
  running, so no other folder is taken by itself. A known machine refuses `--folder` while its kept folder can be used (it changes
  on the Đồng bộ page); when it cannot, that page may not open either, so a folder with a backup and the identity file of this very
  machine is accepted and kept.
- Without a known machine every key file must be readable: a bundle no key opens would count as damaged.
- A bundle still waiting in the old database is compared with Drive and with the copy only inside the copy, once migrated. It is
  sent only when it opens as this machine's bundle of that number. When it cannot be read, the command says so before "yes" only
  if the copy does not hold it, and a refusal for missing numbers adds that waiting for Drive will not bring this one.
  A number that is only a guess (table and index both damaged) never advises against waiting.
- A number read from the old database counts only from 1 to 2³¹−1, and is looked for in the table and in its indexes: a damaged
  index can miss a row without an error.
- The command never opens the live file through Django (its system checks would), so a damaged one cannot stop it. While it works in
  the copy no background thread starts (`shared/background.py`): its own connection would be the live file. The chunks replayed get
  their vectors when the app next fills them.
- Before "yes" it says that this computer becomes that machine, to be done only when the old one is dead or no longer
  used (two computers with one name break sync), and that a database already here is set aside, never deleted.
- Afterwards sync is on under the old name, the owner signs in with the account of the backup, and the next sync
  brings what the other machine sent since.

### Restore from the app (S8 of `docs/plans/sync-safety.md`)
One page restores in every case, from a small server of its own that runs **instead of** the app, on the same
address. Nothing uses the database then, so the copy cannot go stale while the owner reads, and there is one
flow, not two (replaces "prepare while running, swap at the next start"; a backup that turns out bad only costs
a restart).

- **From the app**: "Khôi phục từ bản sao lưu" on the sync page asks once, then ends the app, and the restore page
  opens in the same tab. The question: "Personal Vault sẽ đóng lại và mở trang khôi phục. Chưa có gì thay đổi cho tới
  khi bạn chọn một bản sao lưu và đồng ý. Khôi phục lấy lại bản sao lưu cộng với mọi thứ đã đồng bộ; thay đổi chưa đồng
  bộ sẽ không có trong đó, nên hãy bấm “Đồng bộ ngay” trước nếu muốn giữ." Refused, with the reason, while a sync, a
  backup or a picture is using the folder.
- **At the start**, before migrating, the database is looked at without Django (as in Restore without the old
  database):

| Found | What happens |
|:---|:---|
| Personal Vault or its restore page already runs | the browser opens it; nothing else starts |
| a whole database, with or without sync set up | the app starts |
| no database, and a backup is found in a sync folder | the restore page |
| no database, and a sync folder that cannot be read now | the restore page, with "Thử lại" |
| no database and no backup, or no folder to look in | the app starts (first use) |
| a damaged database | the restore page |
| a database another program holds | its message; the window stays open |

- **The page**: the backups with machine, day and size, newest first, the newest one chosen; "Khôi phục bản này".
  It then prepares the copy (the page says that this can take some minutes, and refreshes itself), shows what the
  command shows before "yes", and the buttons "Khôi phục" and "Không khôi phục". Afterwards the app opens by itself.
- **Leaving without restoring** opens the app: "Bắt đầu mới" when there is no database (a second computer that
  joins), "Cứ mở Personal Vault" when it is damaged, "Quay lại Personal Vault" otherwise. The data is as it was.
- **Missing own bundles** are named in a sentence with what is lost: "Thử lại" first, "Bỏ hẳn các gói này và khôi
  phục" second. Giving up drops every own bundle from the first missing one on, also those that can still be read, and
  the page says so.
- **No folder found, or one that cannot be read**: the message, "Thử lại", and a field for the folder under the
  rules of the command's `--folder`.
- One restore at a time; a second tab shows the same state, and an answer counts only for the restore it was asked
  for. No answer for 30 minutes counts as "no". Closing the browser or the window before "Khôi phục" changes no data.
- Preparing may already keep the chosen folder, write a missing key file back and deliver a bundle that was waiting,
  as the command does: all three are what the app does by itself.
- An update that cannot migrate the database stops the start with its message and does not offer a restore: an older backup
  is the wrong cure for a broken update, and would drop what was not synced.
- The command stays, for emergencies. No text of the page names a command or an option.
- **One program at a time**: the app, the restore page and the command each hold a lock file in the data dir while they
  run; Windows frees it however they end. The port cannot tell: on Windows two servers can share one.
- **A restore cut off** (power, a closed window) while the files are swapped: a marker says so, and the next start or
  restore first puts the old database back whole, or keeps the restored one when the swap had ended.

**Privacy.** The page has no login: the users are in the database that is missing or replaced (part of the design
approved 2026-12-21). It answers on 127.0.0.1 only, refuses forms sent by other sites, and shows machine names,
times, sizes and fixed messages, never a record. `/`, `/admin/` and `/admin/login/` lead to it; every other path but its own forms
answers 404. Its server refuses a body over 64 KiB: a tab of the app that is still open could send a picture, which would lie
unencrypted in a temporary file. After a
restore the owner signs in with the account of the backup.

### Nothing left to guess (S8c, owner 2026-12-24)
Found by trying S8 in a real browser. All texts are fixed; none counts or names a record.

- **Why the restore page is open**, above the backups while one can be chosen (also after a failed try). Nothing when the
  database is whole or held by another program.
  - No database: "Trang này mở vì trên máy này chưa có dữ liệu của Personal Vault. Muốn lấy lại dữ liệu cũ, hãy khôi phục bản
    mới nhất."
  - Damaged: "Trang này mở vì file dữ liệu của Personal Vault trên máy này bị hỏng. Nên khôi phục bản mới nhất; file hỏng được
    cất lại, không bị xóa."
- **What the button to leave does**, above it, in the same two cases.
  - "Bắt đầu mới": "“Bắt đầu mới” mở Personal Vault chưa có dữ liệu nào. Chọn nút này khi đây là máy thứ hai của bạn hoặc bạn
    muốn làm lại từ đầu. Các bản sao lưu vẫn còn nguyên."
  - "Cứ mở Personal Vault": "“Cứ mở Personal Vault” thử mở app bằng file hỏng: app có thể thiếu dữ liệu hoặc báo lỗi. Nếu không
    mở được, trang này sẽ hiện lại."
- **The app cannot open a damaged database**: when migrating fails and the database is then found damaged, the app ends with the
  code of the restore page and one line in the window, no traceback: "File dữ liệu của Personal Vault bị hỏng nên không mở được
  app; trang khôi phục sẽ mở lại." The log names the type of the error. On a whole database a failure to migrate stops the
  start as before.
- **The waiting page finds whichever server opens.** The restore server sends `/admin/login/`, the address a waiting page asks for,
  to the restore page, but answers 404 while it is ending. An answer of 500 or more ends the wait with: "Personal Vault đã chạy
  nhưng báo lỗi. Đóng cửa sổ Personal Vault rồi mở lại; nếu dữ liệu bị hỏng, trang khôi phục sẽ mở."
- **A second start** says "Personal Vault hoặc một lần khôi phục đang chạy trên máy này rồi.", from the first look at the data on.
  The restore command keeps "Personal Vault đang chạy; hãy tắt app trước khi khôi phục."
- **Before "yes"** the page and the command say when the restore leaves changes behind: those of the old database that were never
  sent and are not in the prepared copy either (by their rev; one made before the backup is in the copy). A second sending is no
  loss only when a bundle carried that rev before: a row marked sent without a bundle number never left this machine. A bundle
  that waits in an old database not known to be the backup's machine counts too: nothing delivers it. In a doubt it warns: a warning
  too many costs a look, one too few costs data.
  - Some: "Trên máy này có thay đổi chưa đồng bộ và không có trong bản sao lưu này; sau khi khôi phục, chúng chỉ còn trong file
    before-restore. Muốn giữ thì mở app và đồng bộ trước."
  - The old database cannot be read to its end, and none was found: "Không đọc được hết dữ liệu cũ nên không biết có thay đổi nào
    chưa đồng bộ hay không; nếu có, chúng chỉ còn trong file before-restore."
  - No old database, or none left behind: nothing. A failure here never stops the restore.
- **"Đồng bộ ngay" answers** at the top of the page, the same with and without the PIN:
  - sent and received: "Đồng bộ xong: đã gửi và nhận phần mới."; only sent: "Đồng bộ xong: đã gửi phần mới."; only received or
    applied: "Đồng bộ xong: đã nhận phần mới."; neither: "Đồng bộ xong: không có gì mới." They do not say whose: after a restore
    this machine receives its own bundles.
  - after sending, also: "Đợi Google Drive tải lên xong rồi hãy tắt máy."
  - the next sync has something to send: also "Vẫn còn thay đổi chưa gửi."; a problem of sync or backup stands on the page: also "Còn việc cần xem, ghi ở bên dưới."
    With either one the message is a warning, not a success.
  - it could not run: the error's own message, as an error. Only a computer that has no machine yet gets no message. One that lost its
    keys is told: "Chưa thấy chìa khóa đồng bộ của máy này. Mở Google Drive, đợi nó tải xong rồi thử lại; nếu vẫn thiếu, chép
    các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ."
- **"Sao lưu ngay" answers** "Đã sao lưu xong. Đợi Google Drive tải lên xong rồi hãy tắt máy."; a failure shows as before.

### Looking into a backup (S9a of `docs/plans/sync-safety.md`)
The owner sees what one record looked like on an earlier day, or what is gone or different since. Looking changes nothing;
taking a record back is the next section (S9b). Only with the PIN (approved 2026-12-21): a backup holds NSFW entries too.

**How the owner uses it**
1. *A mistake noticed today.* The review of the story "Mèo" was overwritten. On its page: "Bản cũ", then "20/12/2026 08:15". The page shows both
   versions side by side, "Nhận xét" coloured; "Lấy lại" puts the old text back (next section).
2. *Something is gone.* The owner cannot find a film. On Đồng bộ: "Xem bản cũ", a day, then the list "Đã mất": the film is there, "Xem" shows all it held.

**The pages** (admin; all with the title "Bản cũ")
- **Đồng bộ page**: the link "Xem bản cũ", after "Khôi phục từ bản sao lưu". **Page of an entry** (story, film, person…): the button "Bản cũ", not in the
  small window of the pencil beside a field. Both also show without the PIN and then ask for it, and lead on to where the owner was going.
- **"Bản cũ"**: this machine's backups, newest first, each by its time ("20/12/2026 08:15"; of two made in one minute only the newer). Above them: "Chọn một
  bản sao lưu để xem dữ liệu khi đó khác bây giờ ở đâu. Mở một bản sao lưu mất vài giây." From an entry: "Chọn một bản sao lưu để so “Mèo” khi đó với bây
  giờ. …" (the rest is the same) and each time leads to that entry's comparison. None yet: "Máy này chưa có bản sao lưu nào. Bấm “Sao lưu ngay” ở trang Đồng bộ."
- **The list** for one backup: "So với lúc 20/12/2026 08:15: 3 mục đã mất, 1 mục trong thùng rác, 25 mục đã đổi. Mục thêm sau lúc đó không nằm ở đây." Columns "Tình trạng" ("Đã mất",
  "Trong thùng rác", "Đã đổi"), "Loại", "Tên", and "Xem". In that order of state, entries (story, film…) before other records, then by name; 50 a page
  ("Trang trước", "Trang 1/2", "Trang sau"). A field "Tìm theo tên" (example "ví dụ: Mèo") with "Tìm" and "Bỏ tìm".
  The name is the one in the backup; the search looks at every name the entry had then or has now, without minding capitals.
  Nothing differs: "Không có gì khác: mọi thứ khi đó vẫn còn nguyên." Nothing found: "Không có mục nào tên như vậy trong các mục đã mất hoặc đã đổi."
- **One record**: its kind and name, one sentence on its state, and the table "Trường", "Lúc 20/12/2026 08:15", "Bây giờ", as on the conflict page (What
  the page shows), line breaks kept. When the record is on both sides, the different rows are coloured and have "(khác)" after the field's name.

| State | Sentence |
|:---|:---|
| gone | Mục này không còn trên máy này. |
| gone, and others beside it | … Đi cùng nó và cũng không còn: Ảnh: 3 · Người tham gia: 2. |
| in the trash now, not then | Mục này đang ở trong thùng rác. |
| changed | Các dòng tô màu là chỗ khác nhau. |
| equal | Nội dung khi đó giống hệt bây giờ. |
| here, not in the backup | Khi đó chưa có mục này. |

  Below, for a gone record: "Mục đã mất thì chỉ xem được. Muốn dùng lại nội dung cũ, hãy chép nó vào một mục mới."; for one still here what the next section says; then the links "Mở mục này"
  (when it is here and not in the trash), "Chọn bản sao lưu khác" and "Xem mọi chỗ khác của bản này". "Xem" in the list opens a new tab, so the list stays as it was.
  Before it, for one gone that was NSFW in the backup: "Khi đó mục này là NSFW: nhớ đánh dấu NSFW cho mục mới."

**What counts as different**
- The content the page shows, not the `rev`: a story edited and edited back is equal. "Cập nhật lúc" alone does not count, nor the time something went into the
  trash, nor the place of a credit or a collection item: taking one item out moves all the later ones.
- What went with a gone record (its pictures, credits, collection places) is counted on its page, not listed on its own, unless it was
  deleted on its own before. The delete itself noted what it took. Known limits: a delete from before 2026-12-21 noted nothing, so each is a line; after
  a delete that was undone by the other machine, one deleted alone later may still be counted on the other's page; a credit whose person and work were deleted one on each machine is counted on both pages.
- A record without a name of its own reads as the entries it links, then its date: "Mèo – Nguyễn Văn Thử", "Ví thử – 18/12/2026".
- A linked record that is gone now reads "Tên (đã mất)". An amount reads as money, in the form a field accepts: "1500.00 USD", "45000 VND".
- Known limit: a picture is not shown, only named ("Mèo – 02/06/2026"), with its size among the rows.

**Opening a backup.** A separate process reads the unsealed copy in memory and ends; it never opens the database in use, and no unsealed file is
written. What was read stays in the app's memory until 10 minutes after its last use, so the next pages open at once.
Meanwhile sync and backups go on; opening the restore page or changing the folder answers "Đang đồng bộ; thử lại sau ít giây."

| Case | Text, on the page the owner came from |
|:---|:---|
| Sync is not on | Máy này chưa bật đồng bộ: bấm “Bật đồng bộ” ở trang Đồng bộ. |
| The folder is gone or unreadable | Không đọc được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi thử lại. |
| The backup was cleared meanwhile | Bản sao lưu này không còn: app chỉ giữ một số bản cũ. Chọn một bản khác. |
| It does not open | Không mở được bản sao lưu: file hỏng hoặc thiếu chìa khóa. |
| Its database is damaged | Bản sao lưu này bị hỏng. Chọn một bản khác. |
| Another machine's | Bản sao lưu này không phải của máy này. |
| From a newer app | Bản sao lưu dùng phiên bản app mới hơn; hãy cập nhật app trước. |
| Another one is being opened | Đang mở một bản sao lưu; thử lại sau ít giây. |
| Too long, or any other failure | Chưa đọc được bản sao lưu này. Thử lại, hoặc chọn một bản khác. |

**Privacy.** Without the PIN every page and every search leads to the PIN page before anything is read, whether the backup or the record exists or not.
The services refuse any mode but PRIVATE as well. Addresses hold the backup's time, the kind of record and its id; the search
goes in a POST body. No name in a title, a message or a log; error reports hide the values. Opening takes seconds; when the PIN ends
meanwhile the PIN page opens, as on every page ([privacy.md](../privacy.md) → Mode of a request, "Asked again").

Decisions (owner, 2026-12-24): what is gone with a record is counted on that record's page; the last update and the place in an order do not count as
a change; "Bản cũ" shows on every entry's page, with and without the PIN; a deleted ledger entry can be looked at but not taken back.

### Taking an old version back (S9b; owner, 2026-12-24, 2026-12-25)
Only a record **still here**, in the trash too. One purged, or deleted without a trash, is only shown: copied by hand.

**How the owner uses it**
1. *A review overwritten, then two tags added.* On the film's page: "Bản cũ", "20/12/2026 08:15". Every row that differs has the old side chosen already. The owner picks "Bây giờ" for "Tag", then "Lấy lại":
   the old review is back and the tags stay as they are now.
2. *Thrown away by mistake and changed before that.* The story is in the trash: "Lấy lại" takes it out, with the old content.

**The page** is the record's page of S9a, for a record that is changed or in the trash:
- Each row that differs has two round buttons ("Lúc 20/12/2026 08:15", chosen already, and "Bây giờ"), one choice for a list and for fields that belong together, as on the conflict page. Below: "Dòng nào
  chọn “Bây giờ” thì giữ như đang có." and the button "Lấy lại".
- **Never asked, always as it is now**: the NSFW mark (its row, when it differs, says "(giữ như bây giờ)"), "Tạo lúc", the place of a credit or a collection item, the code and number of decimals of a currency.
  "Sửa lần cuối" becomes the moment of taking back. What comes back is never in the trash; for one in the trash now the page says "Lấy lại thì mục này ra khỏi thùng rác."
- A row that names something gone reads "Tên (đã mất)" (S9a). When there is one: "Những gì ghi “(đã mất)” không lấy lại được: chỗ đó sẽ để trống." For one in the conditions of a self-filling collection instead: "Điều kiện cũ cần một tag đã mất: lấy lại thì bộ này trống cho tới khi bạn sửa điều kiện." Known limit: a tag deleted before the backup was made has its name nowhere, so the row shows its id and no sentence.
- Afterwards: "Đã lấy lại bản cũ.", on the record's own page, or on this page when it has none.

No button, and why:

| Case | Text |
|:-|:-|
| The record has an open conflict | Mục này đang có xung đột chờ bạn chọn. Giải quyết xung đột đó trước rồi hãy lấy lại. (with the link "Mở xung đột") |
| Hidden then, not now: an entry | Khi đó mục này là NSFW, bây giờ thì không. Đánh dấu NSFW cho nó trước rồi hãy lấy lại. |
| The same, in the trash now | Khi đó mục này là NSFW, bây giờ thì không. Lấy nó ra khỏi thùng rác và đánh dấu NSFW trước rồi hãy lấy lại. |
| The same, of a record that belongs to an NSFW entry (a credit, a collection item, a picture) | Khi đó nó thuộc về một mục NSFW, bây giờ thì không. Đánh dấu NSFW cho mục đó trước rồi hãy lấy lại. |
| A tag that was then on an NSFW entry and on no normal one outside the trash, or a group with such a tag and no other in use, whatever holds now | Khi đó tên này chỉ dùng cho mục NSFW nên không lấy lại ở đây được. Muốn dùng lại thì tự đổi tên. |
| Only the mark, the trash or what does not count differs, and it is not in the trash now | Không có gì để lấy lại. |

**The rule.** An ordinary edit, in one transaction. First inside it, each refused with nothing written:
- the PIN still holds, as the stored session says (this click counted), else the PIN page opens;
- the record is here with the rev and the NSFW mark that the page showed, the links of the old version that are gone are those the page knew of (a holder purged while the page was open would empty the row without a word), every choice
  the page offered has a side and there is no other, and none of the cases above holds now.

Then the record as it is now, with the chosen fields of the backup put in and out of the trash, passes the module's own rules (Choosing per field) and is written with a new rev. The outbox gets one ordinary change based on the rev
that was here, so changes not sent yet keep their place, and the other machine applies it like any edit. A link to something gone is left out or emptied, as its delete did; only a tag in the conditions of a self-filling collection stays, so that the list is empty and never wider than asked. The search index and the AI's follow.
Every row on "Bây giờ" and not in the trash: nothing is written.

| Case | Text, on the same page, with the owner's choices kept |
|:-|:-|
| Changed meanwhile | Mục này vừa thay đổi. Xem lại rồi bấm lại. (the choices start again) |
| Every row on "Bây giờ" | Mọi dòng đang chọn “Bây giờ” nên không có gì để lấy lại. |
| A module's rule | Chưa lấy lại được: + the module's own text |
| A link it cannot do without is gone | Chưa lấy lại được: bản cũ cần một mục không còn trên máy này. Chọn “Bây giờ” ở dòng có “(đã mất)”. |
| A link neither here nor known as deleted (after a restore, or it waits in a conflict) | Chưa lấy lại được: một mục mà bản cũ nhắc tới chưa về tới máy này. Đồng bộ rồi thử lại, hoặc chọn “Bây giờ” ở dòng có “(đã mất)”. |
| A clash | Chưa lấy lại được: bản cũ trùng hoặc vướng một bản ghi đang có, ví dụ trùng tên hoặc trùng ID. Sửa bản ghi đó trước, hoặc chọn “Bây giờ” ở dòng đó. |
| Data of the backup that no longer fits this app | Chưa lấy lại được: bản cũ có dữ liệu mà app này không nhận. |
| Purged meanwhile | the page as for a gone record |

**Privacy.** Only with the PIN, asked for before anything is read and again inside the write; the service refuses any other mode. Why the mark must be there first: the old text was written while it was hidden, and
without the mark it would show in PUBLIC and reach the AI's index. The form holds names of fields, a rev, the mark and the ids of what is gone, never a value; the message is a fixed text.
Known limit: a tag or group used nowhere in the backup, with a name the other machine gave it, counts as named here once taken back, as when it is edited here (`vault.md` → Privacy).

Rejected (2026-12-24): bringing a purged record back. Under its old id a picture showed in PUBLIC on the other machine; under a new one the same money could count twice.

### Fresh numbers after a restore (C2 of `docs/plans/sync-safety.md`, 2026-12-22)
A restored machine may not know all the numbers it used (Google Drive still downloading, or the
last file never seen again), and a number used twice is never read by the other machine.
- So every restore moves on: the next bundle is numbered by the clock (seconds since 2026; above the
  highest own number known in any case), and declares every number above the last own one known at that push
  as given up (Slice 8). The clock keeps two restores of one old copy apart. An own file that shows up
  before that push is still received.
- The other machine first applies what it can of the range, closes the rest as for any give-up, and sends back what it
  had applied from it: what the restored machine no longer had comes back. Usually the range is empty and nothing is sent.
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
  nothing); then it receives and applies them. There is no way to restore past a missing or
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
  held own change is never closed by its own resend. A resend made by "Giữ bản máy này" is
  marked sent only by the push that seals it, never by an own bundle received later, until a
  newer version built on it settles here. Changes
  already here are skipped: the same rev, or a rev anywhere in this machine's own
  history of the record (no time limit; a bundle left by a crash, then edited again).
- Push never holds a change back: a local change to a record with an open own conflict
  is sent as usual (the other machine gets an ordinary conflict).
- Own bundles apply before the other machine's. Some own changes were first made on top
  of the other machine's later bundles, so they are held until those apply.
- **A held change whose base now matches the rev here applies by itself** and its
  conflict closes as "applied" (revs never repeat, so this only undoes an order
  problem); retried until a pass applies nothing.
- Catching up never stops the other machine's bundles: they apply as before. A change from the other machine based
  on the rev of a held own change was made on top of it, so it continues that held
  change (as a later change continues a held one); so does one whose history (`earlier_revs`) holds that rev, as when the other
  machine sends its records again: it keeps the base and history it came with. A change from the other machine that
  conflicts while the slot holds an own change it does not continue leaves the slot as
  it is and is skipped here (the other machine has both
  versions and settles them; its choice comes back as a continuation). A bundle of the
  other machine is never rolled back for this. So after a restore, a conflict resolved
  since the backup may come back to resolve again; nothing is lost. A bundle
  that still has to wait (its file became unreadable after it was received) is shown as
  a problem with a fixed text, never silently.
- One bundle per transaction (slice 4); the push runs outside any apply transaction.

Without a restore the only such file is one written before a crash and never marked
sent; its changes are all here already and are skipped.

### Model (in `sync`, not synced)
| Model | Change |
|:---|:---|
| `Machine` | + `last_backup_at`, `last_backup_name`, `backup_problem` (TextChoices: not set up, folder, damaged copy, check failed, other), `backup_problem_at` |
| `OutgoingBundle` | new (2026-12-21): `sequence`, `data` (the sealed bundle), `created_at`; at most one row, gone once delivered |
| `SeenBundle` | new (2026-12-22): `machine`, `sequence`, `digest`, `gives_up` → Slice 7, Files after a gap |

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
- Admin shows times, file names and fixed messages only.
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
  rows equal the backup; sessions gone. Refusals: app running, another
  machine's backup, wrong passphrase, damaged file, newer migrations; each changes
  nothing.
- Catching up: a machine pushes bundles 1..5, a backup taken after 2 is restored, the
  restore applies 3..5 and the result equals the state before the restore; a record
  edited twice around the backup (unsent then, edited again before the push) catches up
  without a conflict; the restored unsent changes are not sent again, and the other
  machine, which edited that record since, gets no conflict; an own change made on top
  of the other machine's later bundle applies after it; a missing or unreadable own bundle makes the restore
  refuse; a local edit made after a bundle was written turns its arrival into a
  conflict, not an overwrite; a local edit to a record with an open own
  conflict is pushed; a peer change on top of a held
  own change applies and later peer bundles go on; a peer change that conflicts with a
  held own change it does not continue (a conflict resolved after the backup) is
  skipped, and later peer bundles go on; a peer bundle that waits
  shows a problem; a crash-leftover own file, then an edit
  of the same record, gives no conflict; own bundles are received once.
- Architecture: `vault` imports no other app.
- The canary stays green.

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
machine between the backup and the restore.

### Two own changes for one conflict slot (owner, 2026-12-09)
After a restore, an own bundle holds record X as an own conflict waiting for
the other machine's change it was based on (a "keep here" resolution); a later own
bundle (a second "keep here" of X) waits for the slot; the other machine's changes of
X conflict with the held own one and are skipped (slice 6 rule), so the later bundle
would wait for ever. So once an apply pass applies nothing, the lowest own bundle that waits **only** for
the slot is applied once without the slot protection: its newer own change takes the slot (the open
conflict keeps the newer version, this machine's record stays untouched); then the
normal passes resume. Only a slot held by an own change is taken; a slot holding the other machine's version
keeps its protection, so a restore still refuses until the other machine's bundle that frees it arrives.

### Files after a gap
- A bundle that waits (its file refused, or one before it missing) changes nothing here until it applies (owner,
  2026-12-22). The files after a gap are opened only to find the bundle that gives the gap up.
- Each one opened there is remembered in `SeenBundle` (SHA-256 and `gives_up`; never a receipt), so an unchanged file
  is not opened again at every sync (1–2 s each). Receiving a bundle deletes that machine's rows up to its number.
- A remembered file that vanished proves a bundle is missing: the problem line and its "nhờ gửi
  lại" button stay.

## Slice 8 — A bundle of the other machine lost for good

### What the owner gets
A bundle that will never arrive (missing from `PV-Sync`, damaged, or refused) no longer
stops sync for ever. On the machine that waits, the problem line in admin gets a button
**"Gói N đã mất hẳn: nhờ máy kia gửi lại"**; the next syncs carry the request to the
machine that wrote it, which sends again, as one bundle, the current state of every
record its lost bundle and the ones after it held; the waiting machine then gives up the
lost numbers and goes on. Nothing is overwritten without the rule table.

Two words used below: **W** is the machine whose bundles are lost (the writer), **R**
the other one.

### Why "send again" and not "skip" (a choice, owner)
Skipping alone leaves R without what the lost bundle held, while W has it: the two
machines would differ in silence until someone edits that record again. Only W can
repair it, so W sends again. Asking is safe even if the bundle was only slow: W's resend
holds everything the skipped numbers held (estimate: it only costs a larger bundle).

### The newest bundle gone from the folder
A gap shows only once a later file exists. When the file of W's newest bundle disappears before R received it (someone tidied the folder), R sees nothing missing.
So at each push W compares its own newest number N with the highest own file H in the folder. H below N: W declares everything from H + 1 given up, as if R had asked (Lost on the way, step 4), and the same push sends it again:
from H + 1 and not only N, since two machines that each lost more than one would otherwise wait for each other for ever. If Drive was only slow, something is sent twice, which harms nothing. When W's identity file is missing too, Drive has not filled the
folder yet (or someone emptied it): W only writes that file, sends nothing, edits included, and the next sync looks again. A push without the declaration would hide the gap from W for good. After a restore the same number goes into the declaration that restore owes (Slice 9).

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
  after the other machine had edited it).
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
- The button, confirmation page and status lines are in admin and show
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
- The canary stays green.

### Deferred
- Giving up automatically after some time (the owner asks, by the button).
- Known limit: if both machines lose a bundle at once, an ask inside a bundle given up is
  lost; the owner asks again.
- Settled in slice 9 (→ Send-backs): a send-back bundle lost twice lost its content.

### Settled in the build (review, 2026-12-09)
- The ask is noted at receipt; the pull scan, stuck at S, receives only a later file
  whose `gives_up ≤ S`; an ask, a declaration or a send-back writes a bundle with no
  item. One open `GiveUp` per machine (a partial unique constraint).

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
   number when its database survived) as given up, records `GiveUp(machine=self, from=K)` to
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

- What this machine changed after the backup and the other machine never received (an NSFW mark included) is as it was in
  the backup; the owner does it again (owner, 2026-12-22).
- Known limit (inference): if the first own bundle after the backup is the lost one and R
  had applied it and the record changed again since (R's edit, or W's in a later bundle R
  applied), the backup's unsent changes go again and make a conflict on R (R keeps its
  version; nothing is lost).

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
- Known limit (rare, inferred by Codex; nothing is lost): a chapter, episode or stage deleted there and kept here once, whose work is later purged there while the same piece is edited here: keeping the work asks about that piece once more.
- Known limit (review): "Giữ bản máy này" that deletes a record leaves the items held
  for a missing link to it open; the owner keeps each one.

### Tests (written first)
- Restore `--give-up`: own 4 missing, 5 readable → restored to 3, 4..5 given up; the other machine, which had applied
  4 and 5, sends them back and the restored machine ends equal to it; one that had not loses them, as announced.
- `--give-up` is part of `restore_backup`, run by the owner only (the guard hook).
- A send-back lost twice is sent again.

### Settled in the build (review, 2026-12-09)
- Order of the restore: the given-up rows K..L are written first (an ask from K pulled
  during the restore is noted), then own bundles below K replay.
- The restore declaration has `asked_at` null (no admin line); an ask meeting it sets
  `asked_at`. `note_ask` compares with the highest own number known, received included.

### Deferred
- Applying own bundles found after a lost own bundle (they are given up).

Decisions (owner, 2026-12-09): split into slice 7 (the slice 6 review items, the restore
bug first), slice 8 (a bundle of the other machine lost), slice 9 (restoring past an own
lost bundle), slice 10 the real run; the writer sends again rather than the receiver only
skipping; bundle format version 2 (`earlier_revs`, `asks`, `gives_up`), version 1
refused (no real sync has run); restoring past an own lost bundle
gives up every own bundle after it too; never give up automatically, only by the owner's
button; a send-back is sent again when its bundle is given up. The rules that hid a record before its change
applied are gone (owner, 2026-12-22: `docs/plans/nsfw-only.md`).

## The key and turning sync on (S5 of `docs/plans/sync-safety.md`, 2026-12-22)

### What the owner gets
Nothing to type or remember. On the sync page (admin now, Phase 9 later), before sync is on: the
folder the app found and the name it proposes for this machine, and one button "Bật đồng bộ". On the
second machine the same page says it will join the machine already in the folder; the same button.
No passphrase, no `.env`, no command. Built in two slices: **the key** (S5a), then **turning on from the
page** (S5b).

### The key (S5a)
- The app makes the key itself: `pv2-` + the UTC time (`yyyymmddhhmmss`) + `-` + an age identity (an X25519
  secret key, 74 characters), e.g. `pv2-20261222083000-AGE-SECRET-KEY-1…`. Bundles, identity files, backups and
  pictures are sealed to its public half, and only the identity opens them. **A key pair, not a passphrase**
  (owner, 2026-12-24): the key is random, so a step made slow to protect weak passwords guarded nothing, cost a second or more per file
  and failed on a busy machine; now it takes milliseconds (measured: 15 MB in 29 ms).
  - The public half is written nowhere, not even in a log: whoever has it can make a file that opens here.
  - A line whose age checksum is wrong (a letter changed by hand) is no key.
  - Older keys (`pv1-…`, a typed passphrase) and what they sealed are not read: nothing was in use (owner, 2026-12-24).
- **Each key has its own file** in the sync base folder (the folder holding `PV-Sync`, `PV-Backup`,
  `PV-Media`): `PV-Chia-khoa-<yyyymmdd of the key>-<first 8 hex digits of the key's SHA-256>.txt` (when a file of that name
  does not hold this key, all 64 digits), so the name gives nothing of the key away; written once with the fixed text below and never rewritten,
  replaced or removed by the app. A key file is the source; the ring in Windows Credential Manager (the
  entry "sync-passphrase", one key per line; a line that is no key is ignored) is each machine's copy: at most 13 keys (what
  fits in the 2,560 bytes Windows gives an entry; the
  oldest that have a file; a key with no file yet is always kept, so none is lost), repaired from the files at the next read when a write was lost
  or failed (a failure is logged without the key, never an error).
- **The keys known** are the union of that ring and every well-formed "Chìa khóa: pv2-…" line in every
  readable `PV-Chia-khoa*.txt` (copies Drive renamed in a clash included; any other line is ignored). One
  service reads them for every use (sync, backup, restore, apply, adding a picture) and writes back what is
  missing (opening a picture tries the ring first, reads the files only when that fails, and writes
  nothing, so a stalled Drive never holds up a picture kept here; 2026-12-22): the ring gets the union; a key the ring has but no file holds gets its file. Repairs run only once
  the machine is set up; turning on reads without writing until its checks pass. The status page only
  compares the ring with the key files (S5b). A folder that cannot be read leaves the ring as it is; opening
  still works with the ring when a file cannot be written, only sealing waits.
- **Order**: by the time inside the key, then by text. Opening tries each in turn. **Sealing uses the oldest key that has a key file
  in the folder** (read back after writing), so the other machine can always get it; if no key has a
  file and none can be written, nothing is sealed (the folder error). Two keys appear only when both
  machines turned on before Drive caught up; both are kept, and both machines end up sealing with the
  older one.
- **Turning on decides the key**: keys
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
  Không có app: mỗi file .age mở được bằng chương trình age (age-encryption.org). Chép phần bắt đầu bằng
  AGE-SECRET-KEY-1 ở dòng cuối vào một file riêng, rồi chạy: age -d -i <file đó> -o <file mới> <file .age>. Bên trong là gzip: gói đồng bộ là JSON, bản sao lưu là SQLite. Ảnh trong
  PV-Media không nén: mở khóa xong là xem được.

  Chìa khóa: pv2-…-AGE-SECRET-KEY-1…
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
  the folder error.
- `manage.py sync_setup` stays for tests and emergencies, without a passphrase: `--name` (optional; the
  proposed name otherwise). `--passphrase-only` is removed. Code names that say passphrase now mean the
  keys.
- Privacy: the key is never logged, shown on a page or put in the database or a URL; it lives in
  Credential Manager and the key files only (owner, 2026-12-21: a leak is the lesser harm than a lost key).
  `sensitive_variables` covers it as it covered the passphrase.
- **Credential Manager cannot be read** (Windows answers with an error, not "no entry"): the keys in the files are used for everything, and Credential Manager is not written, since what it holds is
  not known. No key in the files either: "Windows chưa cho đọc chìa khóa đã lưu trên máy này. Khởi động lại máy rồi thử lại." and no new key is made.
- Known limits: a key is lost only when its file and every machine holding it are lost. Credential
  Manager holds 13 keys; more are read from the files each time. Restoring onto a new machine from
  the page is S8 (C9); the command does it without turning sync on first.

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
- A try run (`scripts\try.cmd`, owner 2026-12-24) looks only in a folder that stands in for Google Drive and refuses every sync
  folder outside it. It has its own data dir, key store entry, port and cookies, no Ideaverse vault, and takes none of the
  owner's settings (`config/env.py`). The mode comes from the launcher's argument, never from the environment it inherits.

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
  never propose the same name even before Drive caught up (C2); a name already used in the folder takes 8, then 10
  characters. The owner may type another (trimmed, made lower case; empty → the proposed one). A name is used when the folder holds an identity
  file, a bundle or a backup under it: Drive may bring the identity file last, and two machines of one name would delete each other's backups. Asked again when the machine first uses the folder ("trùng tên máy", and "Đổi tên" is the way out), unless this machine used the folder before (sent, received its own, backed up or was restored). A used name: "Tên “desktop” đã có trong thư mục đồng bộ. Đặt tên khác, ví dụ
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
- **At any time**, settled or not, while the folder in use can still be read (for a machine with bundles of its own, one without `PV-Sync` was moved away, so it counts as gone):
  - never while a picture added here is not in a bundle, or in one that is not in the folder in use (it waits, or its file is gone), since the copy may be older than the picture: "Ảnh của máy này đang nằm trong thư mục hiện tại. Bấm
    “Đồng bộ ngay” trước, rồi chép cả thư mục sang chỗ mới và chọn lại."
  - for a machine with bundles of its own, never to a copy without the newest one that the folder in use has: "Bản chép này cũ hơn thư mục đang dùng: thiếu lần đồng bộ mới nhất của máy
    này. Chép lại cả thư mục sang chỗ mới rồi chọn lại."

#### The page once sync is on
Name, folder path, "Đổi thư mục" (not in development), the lines it has today, and "Chìa khóa: " with one of:
"có ở máy này và trong thư mục đồng bộ" · "có ở máy này, chưa có trong thư mục đồng bộ (app tự chép ở lần đồng bộ
tới)" · "có trong thư mục đồng bộ, chưa có ở máy này (app tự lấy ở lần đồng bộ tới)" · "có ở máy này; chưa đọc
được thư mục đồng bộ" · "chưa có"; while Windows does not let the key be read: "có trong thư mục đồng bộ; Windows chưa cho đọc chìa khóa đã lưu trên máy này" or, without key files, that bullet's own text. Only generated keys count: "có ở máy
này" when the ring holds one, "trong thư mục" when every one the ring holds has its file. It writes nothing.

#### Privacy and guards
- Every button is a POST and works without the PIN. The page shows no key and no record value; a path is never in a URL or a log.
- `sync_setup` gains `--folder`; without it: the folder in use, else the first one found.
- The harness guard finds the real sync folder through `sync-folder.txt` (`config.env.prod_sync_dir`) and denies
  reading a real `PV-Chia-khoa*.txt` as it denies Credential Manager (Claude's part, not the implementer's).
- Known limits (2026-12-28): two machines given one name, where the second one already synced before any file of the first arrived: until Drive shows both identity files, its backups may push out one of the first one's
  copies of the same day; no record is lost. Failed deliveries on both machines and lost files on both at once: each shows a gap that asking cannot close.
  A sync folder emptied after this machine sent: the first sync only writes the identity file and still answers "không có gì mới"; the next one (at most 15 minutes later) sends again.
  A sync folder copied before Drive had brought every picture: the copy lacks those pictures; the old folder and the machine that added them still have them.
- Known limits: Windows installed again with the old folder still in Drive cannot take back its old name and
  backups from the page yet (S8; the restore command does); a sync folder deleted for good, with no copy anywhere, has no
  button yet.

## One status line (S10 of `docs/plans/sync-safety.md`; owner, 2026-12-25)

### What the owner gets
One sentence that says how sync and backup are, and the one thing to do next with its button. It stands at the top of the admin home
page, which the owner sees every day (and of the page of each app, built from the same template), and at the top of Máy này, where everything the page shows today stays below it under "Chi tiết".

### How the owner uses it
1. **An ordinary morning.** Home page, green: "Không có việc gì phải làm. Sao lưu gần nhất: hôm nay 08:15. Nhận từ máy “laptop-7f3a9c”: hôm qua 21:40." No button.
2. **Three stories added, the laptop about to be closed.** Blue: "Có thay đổi chưa gửi. App tự gửi trong khoảng 15 phút; sắp tắt máy thì bấm “Đồng bộ ngay”."
   with "Đồng bộ ngay". Pressed → Máy này with "Đồng bộ xong: đã gửi phần mới. Đợi Google Drive tải lên xong rồi hãy tắt máy." and the green line.
3. **Google Drive not running.** Yellow: "Không đọc hoặc ghi được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi bấm “Đồng bộ ngay”." with the button.
   One press puts sync and backup right.
4. **The same story edited on both machines.** Yellow: "Có xung đột đang chờ bạn chọn." with "Xem xung đột". An NSFW one, without the PIN: "Có xung đột cần PIN để
   xem." with "Mở NSFW", which leads to the conflicts after the PIN.
5. **Sync not turned on yet.** Yellow: "Chưa bật đồng bộ nên chưa có bản sao lưu nào." with "Bật đồng bộ", which opens Máy này.

### The rule: the first row that holds
One thing at a time; when it is done, the next one shows. Machine names are the only values in a text.

| # | When | Text | Button |
|:-|:---|:---|:---|
| 1 | The disk of the data dir has less than 1 GB free | "Ổ đĩa của máy này gần đầy (còn dưới 1 GB) nên app có thể không lưu được. Dọn bớt ổ đĩa." | — |
| 2 | Sync is not turned on | "Chưa bật đồng bộ nên chưa có bản sao lưu nào." | "Bật đồng bộ" → Máy này |
| 3 | No folder chosen on this computer | "Máy này chưa chọn thư mục đồng bộ." | "Chọn thư mục" → the folder page |
| 4 | Backup: the copy of the database is damaged | "File dữ liệu của app có thể bị hỏng. Bấm “Đồng bộ ngay” để thử lại; nếu vẫn vậy, bấm “Khôi phục từ bản sao lưu” ở trang Đồng bộ." | "Đồng bộ ngay" |
| 5 | Another machine uses this name | "Có máy khác cũng dùng tên của máy này. Đổi tên ở trang Đồng bộ; nếu trang đó không có nút “Đổi tên”, kiểm tra xem đã chọn đúng thư mục đồng bộ chưa." | "Mở trang Đồng bộ" |
| 6 | Sync or backup: a key is missing (this machine's or the other's) | "Thiếu chìa khóa đồng bộ. Mở Google Drive, đợi nó tải xong rồi bấm “Đồng bộ ngay”; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ." | "Đồng bộ ngay" |
| 7 | Sync or backup: the folder failed; or Máy này just found it gone | "Không đọc hoặc ghi được thư mục đồng bộ. Mở Google Drive, đợi nó tải xong rồi bấm “Đồng bộ ngay”." | "Đồng bộ ngay" |
| 8 | A bundle from a newer app | "Có dữ liệu do bản Personal Vault mới hơn tạo. Cập nhật app trên máy này rồi mở lại." | — |
| 9 | Sync or backup failed otherwise (unexpected, a backup that does not verify) | "Lần đồng bộ hoặc sao lưu gần nhất gặp lỗi. Bấm “Đồng bộ ngay” để thử lại." | "Đồng bộ ngay" |
| 10 | An open conflict this mode may see | "Có xung đột đang chờ bạn chọn." | "Xem xung đột" → the open ones |
| 11 | An open conflict that needs the PIN | "Có xung đột cần PIN để xem." | "Mở NSFW" → the PIN, then the open ones |
| 12 | A bundle of this machine is missing or cannot be used (after a restore) | "Đang chờ một phần dữ liệu của máy này. Đợi Google Drive tải xong, app tự nhận tiếp." | — |
| 13 | The next sync has something to send: changes, a sealed bundle that did not leave yet, a request or an answer to one | "Có thay đổi chưa gửi. App tự gửi trong khoảng 15 phút; sắp tắt máy thì bấm “Đồng bộ ngay”." | "Đồng bộ ngay" |
| 14 | A bundle of another machine is missing or cannot be used, and that machine was not asked | "Đang chờ một phần dữ liệu của máy “…”. Đợi Google Drive tải xong, app tự nhận tiếp; nếu đã tải xong mà vẫn vậy, nhờ máy đó gửi lại ở trang Đồng bộ." | "Mở trang Đồng bộ" |
| 15 | Another machine was asked to send something again, the request has left this machine, and what it asks for has not come | "Đã nhờ máy “…” gửi lại. Mở Personal Vault trên máy đó và đợi nó đồng bộ." | — |
| 16 | No backup dated today | "Hôm nay chưa sao lưu. App tự làm trong khoảng 15 phút." | "Đồng bộ ngay" |
| 17 | None of these | "Không có việc gì phải làm. Sao lưu gần nhất: {time}." and, once something came from another machine, " Nhận từ máy “{name}”: {time}." (the latest one) | — |

- Colour: rows 1–11 yellow (to do), 12–16 blue (the app is at it), 17 green. The words say it too, so the colour alone never matters.
- **Why this order**: first what stops the app, then what stops sync and backup, the exact cause before the general one (a missing key also leaves "the folder failed" with the backup). A conflict stands above changes that wait: only
  the owner can end it, and what waits goes out by itself or at the next start. What this machine can send stands above what it waits for.
- Time: "hôm nay 08:15", "hôm qua 21:40", else "22/12/2026 08:15"; local time.
- **"Không có việc gì phải làm", not "Đã an toàn"** (the text first drafted): the app sees that a file is in the Google Drive folder, not that Google uploaded it. With the account full
  or signed out it would call unsafe data safe. Under the line Máy này says: "App không biết Google Drive đã tải lên xong chưa: xem biểu tượng Google Drive trước khi tắt máy."
- "Nhận từ máy …" is when something last arrived here. A machine with nothing new writes no bundle, so "máy kia đồng bộ hôm qua" could not be known.
- On Máy này a button that would only open Máy này is left out.

### What changes beside it
- **The home page never waits for Google Drive.** The line reads the database, `sync-folder.txt` and the free disk space only: what the last run found is kept as a
  problem. Máy này reads the folder anyway and hands what it found to the line.
- **"Đồng bộ ngay" does what the app does every 15 minutes**: the sync, then a backup when one is due, also when the sync failed (not beside another sync: that one looks after its own). So one button answers every row.
- **A backup is due** when none is dated today, or when the last try left a problem: a folder that came back is tried again by itself, not only the next day.
- **An old backup that cannot be removed** leaves no problem: the new one is good, and the next backup tries again (it is logged). Else a good backup would count as failed, and a full one would be made every 15 minutes. The text
  of the folder problem is now "Không đọc hoặc ghi được thư mục sao lưu trong thư mục đồng bộ."
- **Another folder or another name** ends the problems found with the old one; the next sync finds again what still holds.
- **No key at all** on a machine that is set up: sync keeps it as a missing key of this machine, and the backup says "Chưa thấy chìa khóa đồng bộ của máy này. Mở Google Drive, đợi nó tải
  xong rồi thử lại; nếu vẫn thiếu, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ." instead of "bấm “Bật đồng bộ”", a button this machine does not have.
- **A temporary folder that an antivirus still holds** never makes a backup or a restore fail, neither its own at the end nor an old one at the start: it is logged, and a later backup removes it.
- **A full disk is named.** Where the app says that another program holds its data file, or that the database could not be replaced, and where updating the database at the start fails, less
  than 1 GB free on the disk of the data dir gives instead: "Ổ đĩa của máy này gần đầy (còn dưới 1 GB). Dọn bớt ổ đĩa rồi thử lại." At the start the window shows it and stays open. A damaged database still leads to the restore page.

### Privacy
The line has the same rules as Máy này (Pages without the PIN): no number, no record, a bare yes or no for changes that wait, and row 11 for a hidden conflict. With the PIN the texts are the
same, but every conflict is row 10. The home page asks for the login as before.

### Deferred
An API for the line comes with the UI (Phase 9). Known limits: the 15 minutes hold in the real app only (development has no timer); a machine that has been silent for weeks is only seen by its date. After a rename because of a shared name, row 7 can
show until the next backup if the backup met that name before any sync did. A second request to one machine, for a damaged file the owner then deletes, can leave row 15 out until its next bundle arrives.
