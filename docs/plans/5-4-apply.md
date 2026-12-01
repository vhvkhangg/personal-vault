# Plan: Phase 5 · slice 4 · Apply received bundles and the conflict queue

Spec: [modules/sync.md](../modules/sync.md) → Slice 4. Owner approved 2026-12-01.

## Goal
Received bundles are applied in order, a bundle at a time; a record changed on both
machines waits in a conflict queue shown in admin; sync runs by itself in real use.

## Steps (each ends green and committed)
1. `vault.replica` (the write side of `vault.internal`, import-limited to
   `sync.services.apply`): check a record against the model registry (labels, columns,
   ids, `clean_fields` without links), write it as stored (`save_base(raw=True)`; an
   entry's children replaced whole), delete with the local cascade, the local rev
   (row, else the last local tombstone), the links a record points at, and the search
   index update for the entries touched.
2. `sync` models: `Conflict` (one open per record), `Tombstone`, new problem kind
   "cannot apply"; migration.
3. `sync.services.apply`: per bundle in one transaction (re-check `applied_at`), each
   item by the rule table; links checked against this machine plus the bundle until
   nothing changes (missing link → conflict); a unique rule broken here → the item's
   savepoint is undone and the item becomes a conflict; then the closure is checked
   again. Open missing-link conflicts are retried after each run. `sync_now` = push →
   pull → apply; `SyncResult` gains applied bundles and open conflicts.
4. Admin: the conflict list and a read-only page with both versions side by side
   (PRIVATE only; the local version read through `sync.records`); status counts.
5. Automatic sync: `sync.timer` (a thread with a fake clock in tests), started from
   `config/wsgi.py` only when `SYNC_AUTOMATIC` (prod) is on.

## Tests first
`sync/tests/test_apply.py` (rule table, both edited, delete vs edit both ways,
sensitivity, out of order, duplicate, restore after delete, refused bundles, clash,
missing link and its retry), `test_round_trip.py` (a populated database → bundles →
an emptied database → the same rows), `test_conflicts.py` (admin, PUBLIC mode),
`test_timer.py`; canary over applied PRIVATE entries.

## Risks
- Raw saves skip model rules: a field the other machine filled in a way this machine's
  validation refuses rejects the whole bundle (shown, never half-applied).
- Replacing an entry's children deletes and re-inserts them: a row that points at a
  child would lose it (none today: checked by a test over the record table).
- A local unsent link to an entry the other machine deleted is removed by the cascade;
  its later change reaches the other machine as a missing link (inference: rare).
