# Plan: a person without height and weight

**Goal**: "chiều cao (cm)" and "cân nặng (kg)" are gone from people everywhere; the rest is as before. Starts after `first-2-runs.md` is on `main`.
Spec, read first: `docs/modules/people.md` → Slice 1 → Models, Use cases (the refusal text word for word); `docs/modules/finance.md` → the lines of `people` in Slice 1b.
Approved by the owner (2026-12-29): deleting the two columns (destructive migration) and the content of the sync bundles that follows. No real data exists: no conversion. No new dependency.

## Code (`backend/apps/people/`)
- `models.py`: the two fields, their four limits, their checks and messages go. One migration: the two constraints, then the two columns. Existing migrations stay as they are.
- `services/people.py`: out of `PersonDetails`, `PERSON_FIELDS` and the ranges; the new text of `InvalidPersonValue`. `api.py`, `schemas.py` (in, patch, out), `admin/people.py`, `exports.py` (both columns).
- Search at the end for `height_cm`, `weight_kg`, `HEIGHT_CM`, `WEIGHT_KG`, `chiều cao`, `cân nặng`: what stays is old migrations, and the pixels of a picture in `media`.

## Tests first
- `test_person.py`, `test_people_api.py`: `height_cm` is an unknown key for the service (`InvalidPersonValue`, the new text) and is treated by the API as every unknown key there; the answer of a person holds exactly the spec's fields. The range tests go on with the birth year.
- `test_people_admin.py`: neither label on the add and the change page. `test_people_export.py`: the exact columns.
- `backend/tests/test_migrations.py`: a person with both values, a birthday and a note before: afterwards everything else is untouched and the columns are gone.
- `test_relationships.py` (the text), `test_owner_text.py`, the canary factory follow.

## Checks to run
The tests of `people`; in `backend/apps/sync/tests`: `test_round_trip.py`, `test_pick_fields.py`, `test_comparison.py`; in `backend/tests`: `test_owner_text.py`, `test_migrations.py`, `test_architecture.py`, `test_outbox_complete.py`; the canary scan with `-k "people or person"`; the light `check.py` steps.

## Done when
The search finds no leftover and no rule that stays lost its test. No existing migration is changed. A behaviour the spec leaves open: stop and report.
