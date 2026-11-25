# Plan: Phase 2 · slice 6 · Trash

Spec: [modules/vault.md → Slice 6](../modules/vault.md). Owner approved 2026-11-25.

## Goal
Deleting an entry moves it to the trash, where it is restored or purged; trashed entries
vanish from every other read; PUBLIC mode sees only PUBLIC trashed entries.

## Files
- `backend/apps/vault/models.py` + migration — `Entry.deleted_at` (nullable, indexed).
- `backend/apps/vault/selectors.py` — `visible` and `visible_children` drop trashed
  entries; new `in_trash(qs, *, mode)`, `list_trash(*, mode)`, `get_trashed_entry`;
  dedup also reads `in_trash` and marks matches `in_trash`.
- `backend/apps/vault/services.py` — `trash_entry`, `restore_entry`, `purge_entry`,
  `empty_trash` (ids resolved through the right mode-aware selector).
- `backend/apps/vault/schemas.py`, `api.py` — `TrashItemOut`; `/api/trash` list,
  `POST /api/entries/{id}/trash`, `POST /api/trash/{id}/restore`, `DELETE /api/trash/{id}`,
  `POST /api/trash/empty`; dedup match gets `in_trash`.
- Canary — factory trashes a PUBLIC and a PRIVATE note; `Probe.mutates` runs a probe
  inside a rolled-back savepoint; probes for every new endpoint.

## Tests first
`apps/vault/tests/test_trash.py` (services, read-only while trashed, purge cascade and
name index, empty trash by mode), `test_trash_visibility.py` (hidden ids → 404, lists,
counts, tags, dedup `in_trash`, property test that the two scopes split the mode's
entries), API tests, migration round trip; canary: write probes leave the fixtures
unchanged, a PUBLIC write that changes PRIVATE rows is a leak, and a leaky write
endpoint proves the scan catches it.

## Risks
- Changing `visible` touches every selector at once: the existing suites must stay green
  unchanged, which is the point (one filter).
- Purge is a hard delete; services stay the only path so Phase 5 adds the tombstone in
  one place.
