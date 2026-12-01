# Plan: Phase 5 · slice 2 · The bundle format and the keys

Spec: [modules/sync.md](../modules/sync.md) → Slice 2. Owner approved 2026-12-01.

## Goal
A machine has a name and the shared passphrase (in Credential Manager); the changes in
the outbox become one encrypted bundle and can be read back exactly.

## Steps (each ends green and committed)
1. Pin `pyrage` 1.4.0 and `keyring` 25.7.0 (`uv lock`, `/check`); record them in
   `docs/tech-stack.md`.
2. The `sync` app: `Machine` (name, sequence), the `KeyStore` adapter (keyring and a
   fake), `manage.py sync_setup`, the admin status box; import contracts (cross-cutting,
   reads `vault.internal`).
3. Serialisers (Registry): `vault` entry core, names, tag links, tags, groups, reference
   rows; feature apps register their module rows, children and records in `ready()`.
4. `make_bundle` / `read_bundle`: collapse the unsent changes per record, JSON, gzip,
   age; the fixed errors; the schema check.
5. Tests: round trip of every synced model and field, errors, no plain text, setup,
   architecture; gate; code and privacy review.

## Tests first
`sync/tests/test_bundle.py` (round trip, collapse, errors, no plain text),
`sync/tests/test_setup.py` (names, passphrase, KeyStore fake), architecture.

## Risks
- A field forgotten by a serialiser loses data silently at sync: the round trip compares
  every concrete field of every synced model.
- age's scrypt makes each bundle about a second to seal or open (estimate): fine for one
  bundle per push.
