# Plan: Phase 2 · slice 8 · Reference data

Spec: [modules/vault.md → Slice 8](../modules/vault.md). Owner approved 2026-11-26.

## Goal
Countries, languages and currencies (vi/en names, currency symbol and decimals) loaded on
both machines with the same ids, listed read-only in the API, renamed in admin.

## Files
- `scripts/gen_reference_data.py` — run once with `uv run --with babel==2.18.0` and the
  official ISO 4217 list; writes `backend/apps/vault/reference_data.json` (ids and rows
  kept on a re-run, so the file only grows).
- `backend/shared/text.py` — `vietnamese_sort_key()` (pure).
- `backend/apps/vault/models.py` + migrations — `Country`, `Language`, `Currency`; data
  migration that calls a plain loader (insert-only, `apps.get_model`).
- `backend/apps/vault/services.py` — `load_reference_data`, rename and "common" setters.
- `backend/apps/vault/selectors.py` — three list selectors (common first, Vietnamese
  order). `schemas.py`, `api.py` — `/api/reference/...`. `admin.py` — read-only codes.
- `management/commands/load_reference_data.py`; canary probes for the three endpoints.

## Tests first
`test_reference_data.py` (loader, idempotence, keeps edits, fixed ids, decimals, order),
`test_text.py` (sort key), admin and API tests, migration round trip.

## Risks
- CLDR has no Vietnamese name for a few codes: the generator falls back to English and
  lists them, so the owner can rename them in admin.
- The data migration is insert-only and approved with the spec.
