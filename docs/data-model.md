# Data model

The shared core that every module builds on. Module fields are decided in each module
spec (`docs/modules/<module>.md`); this file only holds what is common. Decisions:
[ADR-0003](adr/0003-uuidv7-primary-keys.md), [ADR-0004](adr/0004-entry-base-table.md).

## Core idea

Every main record (a story, a film, an account, a wallet, a note…) **is** an `Entry`
through Django multi-table inheritance: the child table's primary key is also a foreign
key to `vault_entry`. Everything cross-cutting attaches to `Entry`, so it is written
once: sensitivity, tags, names and dedup, rating, favourite, trash, search, collections,
sync and Reader links. Records that only exist inside one entry (a follow-decision
history row, a ledger line) are plain models with a `ForeignKey` to their owner.
No `GenericForeignKey`.

```mermaid
erDiagram
  ENTRY ||--o{ ENTRY_NAME : "has names"
  ENTRY ||--o{ ENTRY_TAG : "tagged"
  TAG ||--o{ ENTRY_TAG : ""
  ENTRY ||--o| FICTION : "is a"
  ENTRY ||--o| FILM : "is a"
  ENTRY ||--o| ACCOUNT : "is a"
  ACCOUNT ||--o{ FOLLOW_DECISION : "history"
```

## `vault.Entry` (Phase 1 skeleton, extended in Phase 2)

| Field | Type | Notes |
|:---|:---|:---|
| `id` | UUID, PK | UUIDv7 from `shared.ids.new_id` |
| `created_at`, `updated_at` | datetime (UTC) | `timezone.now` default in Phase 1; from Phase 2 services set them from the clock adapter |

Planned for Phase 2 (decided in the `vault` spec): `kind` (which child model the entry
is, for listing and routing), `sensitivity` override and `nsfw` flag, `rating`, `favorite`, `deleted_at` (trash), `rev` (sync revision, UUIDv7 per
write), and the effective sensitivity resolution described in [privacy.md](privacy.md).

## Shared tables planned for Phase 2

- **Names** (`EntryName`): `entry`, `text` (NFC), `language` (vi / zh / en / other),
  `normalized` (NFC, case-folded, punctuation removed), `is_primary`. Aliases are names.
  Exact dedup uses `normalized`; fuzzy dedup uses FTS5 (`unicode61` for Vietnamese and
  Latin text, `trigram` for Chinese).
- **Tags** (`Tag`, `EntryTag`): a tag has a `name`, `normalized` name and optional
  `group` (for example ending: HE/BE/OE; pairing: 1v1). Filtering by tags answers
  questions like "HE, 1v1, ancient setting".
- **Reference data**: countries, languages, currencies, keyed by ISO code (unique) with
  a UUIDv7 primary key like every other table.
- **Search index**: FTS5 virtual tables kept in step by services (not by triggers on
  hidden columns, so the privacy filter still applies through selectors).

## Conventions

- Primary keys are UUIDv7 everywhere, including reference and child tables.
- Text is stored NFC. Timestamps are timezone-aware UTC.
- Uniqueness that matters is a database constraint, not only a Python check.
- Deleting a main record moves it to trash (`deleted_at`); hard delete happens only from
  the trash and is recorded for sync as a tombstone.
- Media files are referenced by a path relative to the Drive media folder, never by an
  absolute path.
