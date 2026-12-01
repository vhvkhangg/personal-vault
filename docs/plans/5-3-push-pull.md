# Plan: Phase 5 · slice 3 · Push and pull through the Drive folder

Spec: [modules/sync.md](../modules/sync.md) → Slice 3. Owner approved 2026-12-01.

## Goal
"Đồng bộ ngay" (admin button and `manage.py sync_now`) writes this machine's waiting
changes as one sealed bundle into the sync folder and receives the other machine's
bundles (checked, not applied), with any problem shown in admin.

## Steps (each ends green and committed)
1. Settings: `PV_SYNC_DIR` (real use, unset by default) and `PV_DEV_SYNC_DIR` (default
   under the dev data dir) in `config/env.py`, `SYNC_DIR` per settings module, `None`
   in tests; `.env.example`; the `guard_paths` hook also protects the real sync folder.
2. Models and migration: `Machine.machine_id`, `last_push_at`; `ReceivedBundle`;
   `SyncProblem` (kinds as `TextChoices` with the fixed Vietnamese messages); both added
   to `NOT_SYNCED`.
3. The folder adapter (Pattern: Adapter): list names, read a file, write a new one
   (temporary file, then a rename that refuses an existing name). The machine file
   format beside the bundle format in `sync.bundle`.
4. `sync.services` becomes a package: `setup` (slice 2) and `transfer` (`push`, `pull`,
   `sync_now`, all `@sensitive_variables()`); `vault.services.mark_sent(ids, *, at)`
   marks exactly the changes sealed, in chunks. Only `sync.services.transfer` joins the
   two import allow-lists.
5. Status selector, admin button (POST, PRIVATE only, redirect; the status is read from
   the database, never from the messages store), `sync_now` command.

## Tests first
`sync/tests/test_push.py`, `test_pull.py` (spec → Tests, "laptop" written with the bundle
functions into the same temp folder), `test_setup.py` (status, button, command, PUBLIC
mode refused), the outbox-table test (new models not synced), the hook test.

## Risks
- Google Drive for desktop may hold a conflict copy (`name (1).age`) if both machines
  write the same name at once: such names never match and are ignored (inference), so
  two machines that claim one name before Drive copies either file go unnoticed.
- A file Drive has not finished downloading may read as damaged: it is reported and
  read again at the next sync, never marked received (inference).
- The rename refuses an existing name on Windows (Python docs, verified); elsewhere the
  name is checked first.
