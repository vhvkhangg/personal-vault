# N4b — Picture keys of the old database, and three rare cases

**Goal.** Restoring an older backup loses no picture, leaves no false notice and no conflict that never ends. Runs after N4a. Checked against the code by Codex (2026-12-23).

**Read first.** `docs/modules/media.md` → Keys in the backups; `docs/modules/sync.md` → Slice 5, Catching up after a restore.

## Picture keys (`sync/hooks.py`, `media/services/keys.py`)
`MediaKey` is not synced, so a backup made before this machine's first picture lacks its key. If the key file on Drive is gone too, the only copy left is in the database being replaced.
- After the candidate has caught up, before it is installed, a new restore hook of `media` adds to it every key row of the old database that can be read and that it lacks. It never replaces one it has. The old file is read offline as the machine is (N4a), never through Django.
- An old database that is missing, damaged or without the table: nothing to add, the restore goes on. A row that cannot be read is skipped and logged by id. The hook failing never stops a restore.
- Test: backup → first picture and its key → picture synced → key file removed from Drive → restore the backup → the picture opens. And: a key present in both is kept as the copy has it.
- `media.md` → "Until S7, restoring an older backup drops keys…" goes when this is done (Claude edits the docs).

## 1. A notice that stays (`sync/services/apply.py`)
A bundle that could not apply left `SyncProblem` "gói không áp dụng được"; its retry commits `applied_at`, the app stops before the row is removed, and the next run no longer looks at that bundle.
- Remove the row of that machine, number and kind in the transaction that sets `applied_at` (`_apply_bundle_with`). Rows already stranded: at the start of `apply_received`, remove those whose bundle is applied or given up.

## 2. A held version that was already continued (`_decide`, `_preserve_held_successor`)
A change made directly on the held version already continues it (`base == held rev`). Missing: a later one that reaches it only through its history. Path: the backup has X; the laptop sends X→P (its bundle goes missing), the desktop P→H, the laptop H→T; the desktop restores,
H is held, and the laptop sends T again with base none and history X, P, H. T applies, but H stays open for ever; or T conflicts and is dropped in favour of H.
- **Rule**: an incoming version continues the held one when its base is the held rev **or its `earlier_revs` contains the held rev**. The direct case stays as it is; in the history case keep the incoming base and history as they came.
- Not changed: siblings, stale versions, the same rev again. Tests: the path above with T applying and with T conflicting (T then takes the slot); a sibling whose history lacks H leaves the slot as it is.

## 3. A thread on the wrong database (`assistant/vectors.py`)
Replaying bundles into the copy writes chunks, and their commit starts the vector thread. Connections belong to a thread, so it opens the live database and can hold it while the files are swapped.
- One context flag in `shared/` (a small module, `ContextVar` and context manager) takes the place of `_DEFER_VECTORS`; `defer_vectors()` and `adapters.restore_connection` both use it, `start_vectors` reads it. `sync` still imports nothing of `assistant`.
- The chunks get their vectors when the app next fills them, as after an import. Test with a configured model and a fake worker: no thread starts during a restore, one does after an ordinary apply.

For each of the three: write the failing test first. If a case cannot be reproduced, change nothing for it and report how you tried.

Run the tests of `sync`, `media`, `assistant` and `backend/tests`, then lint, format, types, imports, messages.

**Done when** the tests pass. **Ask-first**: none (no migration, no format change). **Never** run with the real settings or data dir.
