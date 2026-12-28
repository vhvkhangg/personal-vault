# Data model

The shared core that every module builds on. Module fields are decided in each module
spec (`docs/modules/<module>.md`); this file only holds what is common. Decisions:
[ADR-0003](adr/0003-uuidv7-primary-keys.md), [ADR-0004](adr/0004-entry-base-table.md).

## Core idea

Every main record (a story, a film, an account, a wallet, a note…) **is** an `Entry`
through Django multi-table inheritance: the child table's primary key is also a foreign
key to `vault_entry`. Everything cross-cutting attaches to `Entry`, so it is written
once: the NSFW mark, tags, names and dedup, rating, favourite, trash, search, collections,
sync and Reader links. Records that only exist inside one entry (a follow-decision
history row, a reading run, a person's relationship with the owner) are plain models with a `ForeignKey` to their owner.
A chapter, an episode and a stage are too, but sync as records of their own ([work-parts.md](modules/work-parts.md)).
No `GenericForeignKey`.

Rows that join two entries are **link rows** (a credit joins a work and a person, a
collection item an entry and its collection): each has its own `rev`, leaves its ends alone when it
changes, and is visible only when both ends are (`vault.visible_links`). A plain
foreign key from one entry to another (an account's person, a film's source) follows
the same both-ends rule when read, and is set to null when its target is purged.

```mermaid
erDiagram
  ENTRY ||--o{ ENTRY_NAME : "has names"
  ENTRY ||--o{ ENTRY_TAG : "tagged"
  TAG ||--o{ ENTRY_TAG : ""
  ENTRY ||--o| FICTION : "is a"
  ENTRY ||--o| FILM : "is a"
  ENTRY ||--o| PERSON : "is a"
  ENTRY ||--o| ACCOUNT : "is a"
  FICTION ||--o{ CHAPTER : "chapters"
  FILM ||--o{ EPISODE : "episodes"
  ENTRY ||--o{ WORK_ARC : "stages (story, film)"
  ENTRY ||--o{ WORK_RUN : "read (story)"
  FILM }o--o| ENTRY : "adapted from (a story)"
  ACCOUNT }o--o| PERSON : "belongs to"
  ACCOUNT ||--o{ FOLLOW_DECISION : "history"
  PERSON ||--o{ PERSON_RELATIONSHIP : "with the owner"
  PERSON ||--o{ CREDIT : "link row"
  ENTRY ||--o{ CREDIT : "work"
  ENTRY ||--o| WALLET : "is a"
  ENTRY ||--o| NOTE : "is a"
  ENTRY ||--o| COLLECTION : "is a"
  COLLECTION ||--o{ COLLECTION_ITEM : "link row"
  ENTRY ||--o{ COLLECTION_ITEM : "item"
  ENTRY ||--o{ MEDIA : "images (own rev)"
  ENTRY ||--o| PLACE : "is a"
  PLACE }o--o| WARD : "in (official list, not synced)"
  PLACE }o--o| PROVINCE : "in"
  WARD }o--|| PROVINCE : "belongs to"
  ENTRY ||--o| FEED_SOURCE : "is a"
  FEED_SOURCE ||--o{ FEED_ITEM : "fetched (local, not synced)"
  FEED_SOURCE ||--o| FETCH_STATE : "last fetch (local)"
  ENTRY ||--o| ARTICLE : "is a (saved copy)"
  WALLET }o--|| CURRENCY : "in"
  CATEGORY |o--o{ CATEGORY : "children (two levels)"
  WALLET ||--o{ LEDGER_ENTRY : "from (own rev)"
  WALLET |o--o{ LEDGER_ENTRY : "to (transfers)"
  CATEGORY |o--o{ LEDGER_ENTRY : "Thu / Chi"
  CATEGORY ||--o{ BUDGET : "per currency and month (own rev)"
  WALLET ||--o{ RECURRING : "from, to (own rev)"
  CATEGORY |o--o{ RECURRING : "Thu / Chi"
  RECURRING ||--o{ RECURRING_TURN : "one per due day (own rev)"
  LEDGER_ENTRY |o--o{ RECURRING_TURN : "entered as"
  BANK_MAIL |o--o| LEDGER_ENTRY : "entered as (own rev)"
```

## `vault.Entry`

Fields and rules: [modules/vault.md](modules/vault.md) (slice 3). In short: `id`
(UUIDv7), `kind`, `nsfw`, `rating` (1–10), `favorite`, `rev`
(UUIDv7 per write), `created_at`, `updated_at`, `deleted_at` (set while in the trash).
The visibility filter: [privacy.md](privacy.md).

## Shared tables (Phase 2)

- **Names** (`EntryName`): `entry`, `text` (NFC), `language` (vi / zh / en / ja / ko / other),
  `normalized` (NFC, case-folded, punctuation removed), `is_primary`. Aliases are names.
  Exact dedup uses `normalized`; fuzzy dedup uses FTS5 (`unicode61` for Vietnamese and
  Latin text, `trigram` for Chinese).
- **Tags** (`TagGroup`, `Tag`, `EntryTag`): every tag belongs to one group (for example
  ending: HE/BE/OE, single choice; pairing: 1v1); a group with tags cannot be deleted.
  Filtering by tags answers questions like "HE, 1v1, ancient setting".
- **Reference data**: countries, languages, currencies, keyed by ISO code (unique) with
  a UUIDv7 primary key like every other table.
- **Search index**: one FTS5 document per entry (names, other text), kept in step by
  services through `save_with_stamp`; it stores no sensitivity, and searches filter its
  candidate ids through the visibility filter ([modules/vault.md](modules/vault.md),
  slice 7).

## Conventions

- Primary keys are UUIDv7 everywhere, including reference and child tables.
- Text is stored NFC. Timestamps are timezone-aware UTC.
- Uniqueness that matters is a database constraint, not only a Python check.
- Deleting a main record moves it to trash (`deleted_at`); hard delete happens only from
  the trash and is recorded for sync as a tombstone.
- Media files live in the Drive media folder (`PV-Media/`) at a path computed from the
  image's id and upload month, never stored as an absolute path; each machine keeps its own sealed copy in the data dir
  ([modules/media.md](modules/media.md)).

## Sync records (Phase 5)
Entries carry `rev`; so do the synced records that are not entries: tag groups, tags,
reference rows, platforms, credits, finance categories, ledger entries, wallet checks, budgets,
repeats and their due days, collection items and images (a link has its own rev and
leaves its ends alone). `vault.SyncChange` (Hộp thư đi) holds one row per write: record type,
id, base rev, rev, upsert or tombstone, sent, and the number of the bundle that carried
it (so a lost bundle can be sent again). Ids and revs only. Seeded rows share the
fixed `SEED_REV`. Details: [modules/sync.md](modules/sync.md) → Slice 1.
