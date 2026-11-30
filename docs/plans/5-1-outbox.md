# Plan: Phase 5 · slice 1 · The outbox

Spec: [modules/sync.md](../modules/sync.md) → Slice 1. Owner approved 2026-11-30.

## Goal
Every write records a change (record type, id, base rev, rev, upsert or tombstone) in
the same transaction; existing records are recorded once; nothing visible changes.

## Steps (each ends green and committed)
1. `vault.SyncChange` model; the recorder (`record_change`, `record_tombstone`,
   `insert_record`, `save_record`, `delete_record`) in `vault.services`; `create_entry` and `save_with_stamp` record.
2. `rev` on tag groups, tags, platforms, relationships, credits and reference rows; a
   data migration: the fixed seed rev on seeded rows, a new rev on owner-made rows, one
   change per existing entry and owner-made row; reversible.
3. Services: tags and groups, reference edits, platforms, relationships and credits
   through the recorder (`bump_rev` removed); tombstones on purge, empty trash, tag and
   group delete, link removal.
4. The outbox completeness test (every write service, every synced table) and the
   synced-model registry check; admin read-only list.
5. Gate; code and privacy review; docs (data-model, sync-backup, people.md link revs).

## Tests first
`vault/tests/test_outbox.py` (chains, empty changes, tombstones, empty trash, links),
`tests/test_outbox_complete.py` (the scripted run), the migration forward and back.

## Risks
- A write path that skips the recorder loses data at sync time: the completeness test is
  the guard, and it must grow with every module.
- The fixed seed rev must be the same constant on both machines (in code, never random).
