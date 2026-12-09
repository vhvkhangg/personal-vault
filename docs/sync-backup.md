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

Because all writes go through services (AGENTS.md hard rule 4), nothing escapes the
outbox. Until Phase 5 the outbox is simply not written yet; services are still the only
write path, so adding it later touches one place per service: `services.create_entry`
and `services.save_with_stamp` for entries.

Synced records that are not entries (Phase 2 review, 2026-11-26) get a `rev` in Phase
5.1, with a stamp helper like `save_with_stamp` (the records and their units:
[modules/sync.md](modules/sync.md) → Slice 1; links such as relationships and credits
have their own rev and leave their ends' revs alone):
- tag groups and tags (`create_group`, `update_group`, `delete_group`, `create_tag`,
  `rename_tag`, `delete_tag`). Two machines can create the same tag name offline with
  different ids: apply treats "same group and normalized name, different id" as a
  conflict for the owner to choose, never a silent merge;
- the owner's edits to reference rows (`rename_reference`, `set_reference_common`).
  The rows themselves come from `reference_data.json` with fixed ids on both machines,
  so a bundle may point only at rows the receiving machine's file already has;
- purges: `purge_entry` and `empty_trash` must record one tombstone per entry id
  (`empty_trash` deletes in bulk today, so it collects the ids first).

## Push

On app start, on the "Sync" button and every 15 minutes while the app runs:
collect unsent outbox rows → for each, the **full record after the change** (an entry
with its child rows: names, tag links, episodes; child rows have no `rev` of their own
and a child write stamps its entry) plus its
`base_rev` → serialise → encrypt with age (passphrase) → write
`PV-Sync/<machine>-<sequence>.age` (immutable, never rewritten) → mark rows sent.

## Pull and apply

For every bundle from the other machine not yet recorded as applied (tracked by
machine + sequence, so duplicates are ignored and gaps are visible), in one transaction:

```mermaid
flowchart TD
  change[Incoming change<br/>record, base_rev, rev] --> same{local rev == incoming rev?}
  same -- yes --> skip[Already applied: skip]
  same -- no --> base{local rev == base_rev<br/>or one of earlier_revs?<br/>or record absent and base_rev empty}
  base -- yes --> apply[Apply record]
  base -- no --> conflict[Add to conflict queue<br/>keep local untouched]
```

- Delete on one side and edit on the other is a conflict.
- A sensitivity change is just a field change and follows the same rule.
- The conflict screen shows both versions field by field; the owner keeps this
  machine's version or takes the other's (whole record; per field later if needed),
  which becomes a new local write sent based on the other machine's rev
  ([modules/sync.md](modules/sync.md) → Slice 5).

## Backup and restore

- Daily `VACUUM INTO` a temporary file → encrypt with the same passphrase →
  `PV-Backup/` in the Drive folder, by each machine. Keep 14 days with a backup and 12
  months ([modules/sync.md](modules/sync.md) → Slice 6).
- A restore command decrypts a chosen backup into the app data dir after moving the
  current database aside (never deleting it); the next sync re-applies this machine's
  own bundles made after the backup. An own bundle lost for good is given up with
  `--give-up`; the other machine sends back what it had received from it
  ([modules/sync.md](modules/sync.md) → Slices 8–9).
- The test suite restores into a temporary database; the owner rehearses a manual
  restore once per major phase.

## Keys

One passphrase typed by the owner, stored once per machine in Windows Credential
Manager through `keyring`. Used for sync bundles, backups and PRIVATE media. Losing it
means losing the backups; the owner keeps copies in a password manager and on paper.

## Required tests

Both edited, delete vs edit, sensitivity change, out-of-order bundles, duplicate
bundle, backup → restore round trip.
