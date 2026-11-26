# Plan: Phase 3 · slice 1 · Work base and fiction

Spec: [modules/vault.md → Phase 3](../modules/vault.md),
[modules/fiction.md](../modules/fiction.md). Owner approved 2026-11-26.

## Goal
Stories the owner can add, edit, filter and search (API and admin), on a `Work` base
that films reuse in the next slice without changing a rule.

## Files
- `vault/models.py` — abstract `Work` (country, original language, year, release
  status, status, progress, creators text, review) and its enums.
- `vault/services/works.py` — `create_work`, `update_work` (Template Method: a module
  passes its own checks); references resolved by mode.
- `apps/fiction/` — `Fiction(Entry, Work)` with `format`, `chapter_count`; services,
  selectors (through `entry_rows`), schemas, API, admin, search source, kind registered
  PUBLIC; migration.
- Architecture test: other apps may import `apps.vault.models.Work` and its enums.
- Canary — PRIVATE stories (NSFW, override) with the canary in names, creators, review;
  probes for every fiction endpoint, writes included.

## Tests first
`vault/tests/test_works.py` (shared rules on a test model), `fiction/tests/test_fiction.py`
(create, update, formats, filters, tags), `test_fiction_visibility.py` (hidden and
trashed → 404, property test for the list), API and admin tests.

## Risks
- First real module: the vault entry points get used for the first time; anything
  missing is added to vault, not worked around in fiction.
