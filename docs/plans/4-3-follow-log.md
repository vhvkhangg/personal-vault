# Plan: Phase 4 · slice 3 · Follow decision log

Spec: [modules/people.md](../modules/people.md) → Slice 3. Owner approved 2026-11-29.

## Goal
A history of follow decisions on every account, the current one shown and filterable,
and an account saved with its first decision in one step.

## Files
- `apps/people/models.py` — `FollowStatus`, `FollowDecision` (child of `Account`); migration.
- `apps/people/services/decisions.py` — add, update, remove (each stamps the account);
  `create_account` takes an optional first decision.
- `apps/people/selectors.py` — the current decision annotated on every account row
  (status, date, reason), the status filter, the history through `visible_children`.
- Schemas, API (`/api/accounts/{id}/decisions`, `/api/decisions/{id}`), admin (history
  and new-decision fields on the account page, a decision page), export columns.
- Canary: decisions on Công khai, Cá nhân and trashed accounts; probes for every
  endpoint and the status filter.

## Tests first
`people/tests/test_decisions.py` (statuses, current decision, dates in Vietnam time,
limits, first decision on create, filter, 404s, property test), API, admin and export.

## Risks
- The current decision is a subquery per account row: one query for a list, kept with
  the other annotations.
