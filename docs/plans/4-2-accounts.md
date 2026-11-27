# Plan: Phase 4 · slice 2 · Accounts and platforms

Spec: [modules/people.md](../modules/people.md) → Slice 2. Owner approved 2026-11-27.

## Goal
Social-media accounts with their platform, identity (handle, id, link), names and the
person behind them; Công khai by default, Cá nhân through the vault sensitivity; twelve
seeded platforms the owner can extend.

## Files
- `apps/people/models.py` — `Platform` (name, normalised name, seeded), `Account(Entry)`
  (platform, handle, external id, link, person, note) with the identity constraints.
- `apps/people/migrations` — schema, then the platform seed (fixed ids, insert-only,
  reverse removes unused seeded rows; data migration approved with the spec).
- `apps/people/services.py`, `selectors.py`, `schemas.py`, `api.py`, `admin.py`,
  `exports.py`, `search_sources.py` — accounts and platforms beside people; kind
  `people.account` PUBLIC by default.
- Canary: accounts Công khai and Cá nhân (NSFW, override), one trashed, one PUBLIC
  account of a PRIVATE person, an owner-added platform used only by PRIVATE accounts;
  probes for every new endpoint, the identity clash included. The purge exemption also
  covers a link cleared (`SET_NULL`) when its other end is purged.

## Tests first
`people/tests/test_accounts.py` (identity rules, clash answers in both modes, person link,
updates), `test_platforms.py` (seed ids, PRIVATE-only management, visibility of added
platforms), visibility property test, API, admin and export tests.

## Risks
- The identity clash must not tell a hidden account apart from a missing one beyond the
  fixed "Đã có trong mục riêng tư" (the dedup rule).
- A person link is a column on the account: every answer reads it through the
  both-ends rule, never the raw foreign key.
