# Plan: Phase 3 · slice 2 · Film

Spec: [modules/film.md](../modules/film.md). Owner approved 2026-11-26.

## Goal
Films and series on the `Work` base, with a style (live action, animation) and an
episode list the owner ticks off; counts come from the list.

## Files
- `apps/film/` — `Film(Entry, Work)` (`format`, `style`, `cast_text`) and `Episode`
  (child of the film); services (create/update on `vault.create_work`/`update_work`,
  episode writes that stamp the film), selectors (through `entry_rows`, episode counts
  annotated, episodes through `visible_children`), schemas, API, admin (episodes
  read-only), search source, kind registered PUBLIC; migration.
- Canary — PUBLIC and PRIVATE films with episodes; probes for every endpoint.

## Tests first
`film/tests/test_film.py` (create, update, styles, filters, Work rules),
`test_episodes.py` (add range, cap, mark/unmark with dates, up to, remove, counts),
`test_film_visibility.py` (hidden/trashed → 404 for films and episodes, property test),
API and admin tests.

## Risks
- Second module on the same base: shared code stays in vault; fiction and film keep
  their own thin app files (two copies, merged only on a third).
