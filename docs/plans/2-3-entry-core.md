# Plan: Phase 2 · slice 3 · Entry core and canary harness

Spec: [modules/vault.md → Slice 3](../modules/vault.md). Owner approved 2026-11-25
(rating 1–10, favourite yes/no, no visible feature yet, internal scope deferred,
read-only API).

## Goal
Every later module gets one tested visibility filter and an automatic leak scan.

## Files
- `backend/shared/privacy.py` — add `Sensitivity`; move `request_mode()` here so `vault`
  does not depend on `users` (users re-exports it).
- `backend/apps/vault/models.py` + migration `0002` — `kind`, `sensitivity_override`,
  `nsfw`, `rating` (1–10 check constraint), `favorite`, `rev`.
- `backend/apps/vault/kinds.py` — registry: `register(kind, *, public_by_default)`.
- `backend/apps/vault/sensitivity.py` — `public_entries()` (one database condition) and
  `effective_sensitivity(entry)`; the only place the resolution order is written.
- `backend/apps/vault/selectors.py` — `visible(qs, *, mode)` as a subquery on entry ids
  (works for `Entry` and every child model), `visible_children(qs, *, mode, owner)`,
  `list_entries(*, mode)`, `get_entry(entry_id, *, mode)` → `EntryNotFound`.
- `backend/apps/vault/services.py` — `stamp_write`, `set_sensitivity`, `set_rating`,
  `set_favorite` (ids resolved through `get_entry`).
- `backend/apps/vault/schemas.py`, `api.py` — `GET /api/entries` (paginated),
  `GET /api/entries/{id}`; mounted in `config/api.py`.
- `backend/tests/canary/` — `testapp` (test-only app: `CanaryNote(Entry)` with text
  fields, child `CanaryLine`, one correct and one deliberately leaky endpoint), `factory.py`,
  `probes.py`, `scan.py`, `test_canary.py`. Test settings install `testapp`.
- `backend/tests/test_architecture.py` — id-only `__str__`; selectors take `mode`.
- `pyproject.toml` — layers gain `kinds` and `sensitivity` below selectors.

## Tests first
- `apps/vault/tests/test_visibility.py`: each resolution path; conditional default;
  unregistered kind; child models and child records; PRIVATE mode sees all; hypothesis
  property: `visible()` and `effective_sensitivity()` always agree.
- `apps/vault/tests/test_services.py`: hidden id → `EntryNotFound` like a missing one;
  rating bounds; `stamp_write` changes `rev` and `updated_at`.
- `apps/vault/tests/test_entries_api.py`: list/detail per mode, 404 for hidden.
- `tests/canary/test_canary.py`: scan passes on real endpoints, fails on the leaky one;
  positive control; differential; four session states; unprobed pattern fails.

## Risks
- Scan maintenance: each slice adds probes (by design: forgetting one fails the test).
- Subquery filter performance: fine for one user on SQLite; revisit only if measured.

## Owner can use at the end
No screen change (approved); the guarantee is the green canary scan in CI.
