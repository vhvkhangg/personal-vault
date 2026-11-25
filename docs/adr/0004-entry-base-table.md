# ADR-0004: Main records inherit a shared Entry table

Date: 2026-11-24 · Status: accepted

## Context
Tags, sensitivity, trash, names and dedup, search, collections, sync and Reader links
apply to every kind of main record. Implementing them per module repeats the privacy
rules (risk of leaks) and the sync logic (risk of data loss). `GenericForeignKey`
cannot be joined or constrained by the database. The old repo used a shared Entry
table successfully (its ADR-0005).

## Decision
Every main record inherits `vault.Entry` through Django multi-table inheritance. The
cross-cutting features attach to `Entry` with normal foreign keys. Records that live
only inside one entry are plain models with a `ForeignKey` to their owner. No
`GenericForeignKey`.

## Consequences
- One visibility filter, one tag table, one trash, one sync path for all modules.
- Reading a child record joins `vault_entry`; acceptable for a single-user SQLite app.
- `Entry` changes affect every module, so its migrations are reviewed with
  `/migration-review` and kept additive.
