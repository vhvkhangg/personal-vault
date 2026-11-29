# Plan: Phase 4 · slice 4 · Quick check

Spec: [modules/people.md](../modules/people.md) → Slice 4. Owner approved 2026-11-30.

## Goal
Paste a link, @handle, id or name and see whether the account exists and what was
decided; otherwise add it prefilled, with its first decision, in one step.

## Files
- `apps/people/links.py` — pure reading of the pasted text: cleaned link, handle from a
  link, the seeded platform for a host (fixed ids), the readings of a plain token.
- `apps/people/selectors.py` — `check_account(text, *, mode, platform_id)`: link, handle,
  id and name readings; visible matches with the decision badge and a trash mark;
  hidden matches only as the two fixed flags; the prefill.
- Schemas and `POST /api/accounts/check`; an admin "Kiểm tra nhanh" page (box, results,
  prefilled add form through the services) linked from the account list.
- Canary: fixed PRIVATE handle, id and link; probes with each and with every PRIVATE
  name; the private flags left out of the differential, as for dedup.

## Tests first
`people/tests/test_links.py` (pure reading), `test_quick_check.py` (each reading,
platform guess and limit, order and the limit of 10, badge, trash, PUBLIC-mode flags,
prefill), API and admin tests.

## Risks
- A hidden match must change only the two fixed flags, never the matches, their order
  or the prefill (which depends on visible exact matches only).
- Stored links are compared after cleaning in Python over the accounts that have a
  link: fine for one owner's few thousand accounts (estimate).
