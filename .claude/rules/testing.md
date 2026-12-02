---
paths:
  - "**/tests/**"
  - "**/test_*.py"
  - "**/conftest.py"
---

# Testing rules (adapted from ECC `python-testing` and `django-tdd`)

## What to test first
Write the failing test before the code for every business rule and every privacy rule.
Plumbing (settings, admin registration) needs no test-first.

## Layout and style
- Tests live in `backend/apps/<app>/tests/` (unit and integration for that app) and
  `backend/tests/` (cross-app: canary scan, architecture checks).
- File `test_<topic>.py`, function `test_<behaviour>_<condition>` reading as a sentence.
- Arrange / act / assert, one behaviour per test. Plain `assert`.
- Factories are small functions in the app's `tests/factories.py` that call **services**,
  so tests exercise the real write path. No factory-boy.
- Mark DB tests with `@pytest.mark.django_db`; integration tests use real SQLite, never a
  mocked ORM.
- External systems are replaced by fakes that implement the adapter `Protocol`; do not
  `mock.patch` internals of our own code.
- Freeze time through the clock adapter, not by patching `datetime`.

## Data
- Only synthetic data. Never real names, accounts, titles or amounts from the owner.
- Every PRIVATE test record contains the string `CANARY-PRIVATE` in at least one text
  field, so the canary test can detect leaks.

## Required kinds of tests
- Privacy: canary scan over every registered endpoint in PUBLIC mode; hypothesis property
  test for visibility rules (or every combination of a small finite space, see
  `privacy.md`); 404 (not 403) for PRIVATE detail in PUBLIC mode.
- Sync (Phase 5): both-edited, delete-vs-edit, sensitivity change, out-of-order bundle,
  duplicate bundle.
- Migrations: forward and backward (`/migration-review`).
- API contract: the generated OpenAPI schema is checked in a test.

## Coverage
Branch coverage ≥ 90% for `users`, `vault`, `sync` and privacy code; ≥ 80% elsewhere.
Do not write tests only to raise coverage; cover behaviour.
