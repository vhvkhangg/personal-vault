# Plan: Phase 2 · slice 7 · Search

Spec: [modules/vault.md → Slice 7](../modules/vault.md). Owner approved 2026-11-25.

## Goal
Global search (grouped by module, 50 in all) and module search (paged, 100 in all) over
one FTS5 document per entry; PUBLIC answers never depend on PRIVATE entries.

## Files
- Migration — `vault_search_words` / `vault_search_trigram` (FTS5) and a trigger that
  drops an entry's rows when the entry is deleted.
- `backend/apps/vault/internal.py` — reads of every row (PRIVATE, trashed) for indexing;
  import-linter contract: no `api`, `admin` or `schemas` module imports it.
- `backend/apps/vault/search_sources.py` — Registry: kind → source; built-in names and
  tag names for every kind.
- `backend/apps/vault/indexing.py` — `index_entry`, `rebuild_index`; called from
  `save_with_stamp` and `rename_tag`. `adapters.py` — document rows and match SQL.
- `backend/apps/vault/selectors.py` — `search_global(text, *, mode, tag_ids)`,
  `search_module(text, *, mode, module, tag_ids, limit, offset)`; filter, then rank.
- `schemas.py`, `api.py` — `/api/search`, `/api/search/module`.
- `management/commands/rebuild_search_index.py`.
- Canary — probes for both endpoints with every PRIVATE name and the secret tag name.

## Tests first
`test_search_index.py` (writes, tag rename, purge, rebuild equals incremental),
`test_search.py` (matching, ranking, filters, caps, grouping, `more`),
`test_search_visibility.py` (hidden and trashed entries, property test), API tests,
architecture test for `vault.internal`.

## Risks
- `save_with_stamp` gains a side effect (re-index) on every write: cheap at this scale,
  and the one place keeps it from being forgotten.
- Ranking in Python over visible candidates: fine for a personal vault; candidates are
  never cut before the visibility filter.
