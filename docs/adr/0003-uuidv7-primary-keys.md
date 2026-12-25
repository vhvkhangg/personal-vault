# ADR-0003: Every primary key is a UUIDv7

Date: 2026-11-24 · Status: accepted

## Context
Two machines create records offline and exchange them. Auto-increment ids collide
across machines (a lesson from the old repo) and leak counts in URLs. UUIDv4 avoids
collisions but scatters inserts in the B-tree index. UUIDv7 is time-ordered and
collision-free. Python 3.14 provides `uuid.uuid7()` (verified 2026-11-25).

## Decision
All tables, including child and reference tables, use
`UUIDField(primary_key=True, default=shared.ids.new_id, editable=False)`, where
`shared.ids.new_id` wraps `uuid.uuid7()`. URLs carry these ids only.

## Consequences
- Records keep their id across machines; sync needs no id mapping.
- Ids encode creation time (millisecond precision); acceptable for a single-user app.
- Sync revisions (`rev`) use the same generator, but for one computed from the rev before it (`shared.ids.next_rev`, [sync.md](../modules/sync.md) → Slice 1).
