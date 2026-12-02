# Plan: Phase 5 · slice 5 · Resolving conflicts in admin

Spec: [modules/sync.md](../modules/sync.md) → Slice 5. Owner approved 2026-12-02.

## Goal
The conflict page gets "Giữ bản máy này" and "Lấy bản máy kia"; the choice is applied
here, closes the conflict and travels to the other machine based on the incoming rev, so
the other machine applies it by the slice 4 rule.

## Steps (each ends green and committed)
1. `vault.services.outbox.record_resolution`: mark the record's unsent changes sent, record
   one change with the given base, rev and operation.
2. `vault.replica`: `restamp` (a new rev on a record kept as it is) and `write_chosen`
   (the other version written as received with a new rev; this machine's hide kept:
   NSFW as it was, else the PRIVATE override). Import-linter: `sync.services.resolve` may
   use replica.
3. `sync.services.resolve`: `keep_here` / `take_there` in one IMMEDIATE transaction:
   PRIVATE mode only, open conflict, the seen revs still current; keep = the other
   machine's hide again + restamp (or a tombstone when absent here); take = links
   checked, written in a savepoint (clash → refused), or deleted with the local cascade;
   then `record_resolution`, the `Tombstone` row removed, the conflict closed.
   `ConflictClosed` gains three values (choices-only migration 0005).
4. `sync.services.apply`: a record held for a clash is retried with the missing links,
   closing as "đã áp dụng khi hết trùng".
5. Admin: the detail gains the two revs and which choice deletes; two POST views
   (PRIVATE-only on their own), a confirmation page for a deleting choice, fixed messages.

## Tests first
`sync/tests/test_resolve.py`: every kind × choice (record, outbox, conflict), stale revs,
closed, PUBLIC mode, refused take (missing link, clash), hide kept both ways (override and
NSFW), the pushed item (base = incoming rev), the laptop's answer applies, both sides
resolving → one new conflict; a clash retried by itself (`test_apply.py`); admin views
(`test_conflicts.py`): buttons, confirmation, PUBLIC refused, messages without values.

## Risks
- The resolution's base is the other machine's rev, not this one's: the outbox chain is
  broken on purpose for that record (the earlier unsent changes are marked sent with it).
- "Lấy bản máy kia" skips service rules like apply does (the other machine ran them).
- A deletion by resolving is permanent on both machines (confirmed; no backup until
  slice 6).
