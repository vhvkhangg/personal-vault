# Sync and backup design

Requirements: [PROJECT-BRIEF.md §4.4 and §5](PROJECT-BRIEF.md). Built in Phase 5; the
details below are the intended design and are confirmed in the `sync` spec. Changing the
bundle format needs the owner's approval.

## Principles

- Two machines, symmetric, both hold all data, both can write, never online together.
- The only shared medium is files in a Google Drive for desktop folder. The open SQLite
  file is **never** placed there.
- Conflicts are never resolved automatically; the owner chooses.

## Write path (from Phase 2 on)

Every service write runs in one transaction that:

1. writes the record and sets a new `rev` (UUIDv7) on its entry;
2. adds an **outbox** row: entity type, entity id, `base_rev` (the rev before this
   write, empty for a create), new `rev`, operation (upsert / tombstone).

Because all writes go through services (CLAUDE.md hard rule 4), nothing escapes the
outbox. Until Phase 5 the outbox is simply not written yet; services are still the only
write path, so adding it later touches one place per service.

## Push

On app start, on the "Sync" button and every 15 minutes while the app runs:
collect unsent outbox rows → for each, the **full record after the change** plus its
`base_rev` → serialise → encrypt with age (passphrase) → write
`PV-Sync/<machine>-<sequence>.age` (immutable, never rewritten) → mark rows sent.

## Pull and apply

For every bundle from the other machine not yet recorded as applied (tracked by
machine + sequence, so duplicates are ignored and gaps are visible), in one transaction:

```mermaid
flowchart TD
  change[Incoming change<br/>record, base_rev, rev] --> same{local rev == incoming rev?}
  same -- yes --> skip[Already applied: skip]
  same -- no --> base{local rev == base_rev?<br/>or record absent and base_rev empty}
  base -- yes --> apply[Apply record]
  base -- no --> conflict[Add to conflict queue<br/>keep local untouched]
```

- Delete on one side and edit on the other is a conflict.
- A sensitivity change is just a field change and follows the same rule.
- The conflict screen shows both versions field by field; the owner picks A, B or per
  field, which becomes a new local write (and so a new outbox change).

## Backup and restore

- Daily `VACUUM INTO` a temporary file → encrypt with the same passphrase →
  `PV-Backup/` in the Drive folder. Keep 14 daily and 12 monthly copies.
- A restore command decrypts a chosen backup into the app data dir after moving the
  current database aside (never deleting it).
- The test suite restores into a temporary database; the owner rehearses a manual
  restore once per major phase.

## Keys

One passphrase typed by the owner, stored once per machine in Windows Credential
Manager through `keyring`. Used for sync bundles, backups and PRIVATE media. Losing it
means losing the backups; the owner keeps copies in a password manager and on paper.

## Required tests

Both edited, delete vs edit, sensitivity change, out-of-order bundles, duplicate
bundle, backup → restore round trip.
