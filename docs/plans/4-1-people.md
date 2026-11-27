# Plan: Phase 4 · slice 1 · Person and Relationship

Spec: [modules/people.md](../modules/people.md) → Slice 1. Owner approved 2026-11-27.

## Goal
People with roles, names and a few facts, linked to each other, usable in admin, search,
dedup and the export; "Chính tôi" never PUBLIC.

## Files
- `apps/vault` — kinds registry: a `never_public` condition (like NSFW, over the
  override) and its use in the effective-sensitivity rule and its SQL form;
  `selectors.visible_links` (every end visible and live); `admin_kit.py` with the admin
  code fiction, film and people share (trash on delete, primary-name field, live rows).
- `apps/people/` — `Person(Entry)`, `Relationship`; services (create/update person,
  add/update/remove relationship, stamping both ends), selectors, schemas, API, admin,
  search source, exporter; kind registered by role; migration.
- `apps/fiction`, `apps/film` admins move onto the vault admin kit (no behaviour change).
- Wiring: `INSTALLED_APPS`, routers `/people` and `/relationships`, import-linter
  container, `ALLOWED_NAMES` for the admin kit.
- Canary: persons by role (PUBLIC and PRIVATE, "Chính tôi", NSFW, override, trashed) and
  relationships public–public, public–private, private–private; probes for every
  endpoint and filter.

## Tests first
`people/tests/test_person.py` (fields, ranges, birthdays, one "Chính tôi", PUBLIC-mode
refusals), `test_relationships.py` (order, no self link, duplicates, stamps, `in_contact`),
`test_people_visibility.py` (role × NSFW × override property; links shown only when both
ends are), API, admin and export tests; vault tests for `never_public` and
`visible_links`.

## Risks
- `never_public` changes the effective-sensitivity rule in two forms (Python and SQL):
  both are tested against each other, as the existing rule is.
- The admin kit touches fiction and film admins: their tests must stay green unchanged.
