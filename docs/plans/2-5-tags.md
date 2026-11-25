# Plan: Phase 2 · slice 5 · Tags

Spec: [modules/vault.md → Slice 5](../modules/vault.md). Owner approved 2026-11-25.

## Goal
Tag groups and tags managed in admin; entries filtered by all of several tags; PUBLIC
mode never shows a tag or a count that only hidden entries justify.

## Files
- `backend/shared/text.py` — `capitalize_words()` (first letter of each word).
- `backend/apps/vault/models.py` + migrations — `TagGroup`, `Tag`, `EntryTag`; seed
  data migration (insert only; plain functions with `apps.get_model`; reverse removes
  only the seeded rows that no entry uses).
- `backend/apps/vault/services.py` — group and tag create/update/delete, `tag_entry`,
  `untag_entry` (single-choice replacement; entry writes stamped).
- `backend/apps/vault/selectors.py` — `list_tag_groups(*, mode)` (visible tags and
  counts), `list_entries(*, mode, tag_ids)` (AND), `list_entry_tags(entry_id, *, mode)`.
- `backend/apps/vault/admin.py` — group and tag admin through services (save, delete,
  bulk delete); forms validate names through the services.
- `backend/apps/vault/schemas.py`, `api.py` — `/api/tags`, `?tags=` filter,
  `/api/entries/{id}/tags`.
- Canary — a PRIVATE-only tag with the canary; PRIVATE notes also share a PUBLIC tag;
  probes for tags, filter (tag ids in the id loop) and entry tags.

## Tests first
`apps/vault/tests/test_tags.py` (services, single choice, deletes, capitals, seed data
present), `test_tag_visibility.py` (PUBLIC listing and counts, filter, hidden entry,
property test), `test_tags_admin.py` (admin goes through services), API tests.

## Risks
- Seed migration is a data migration: insert-only, approved with the spec.
- `delete_tag` stamps every entry that had the tag (needed for sync); fine at this scale.
