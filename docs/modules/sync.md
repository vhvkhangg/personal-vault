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
