# pre9-15: a restore keeps later hides and deletes (S7a of `sync-safety.md`)

**Goal**: when the database being replaced can be read, everything hidden or deleted for good in it since the backup
stays so after the restore, even when the bundle files that said so are gone.

**Read**: `docs/modules/sync.md` → "Restoring keeps hides, and works without a readable database": all of it; build
**S7a** only (Carrying over, its texts, Privacy, Tests, Known limits). Then "Hides read ahead" (Slice 7), "Hides are never
lost by giving up" (Slice 8), "Hides" (Slice 9), "Catching up after a restore" (Slice 6).
**Approved** (owner, 2026-12-22): the spec. No new dependency, model, migration, or change to the bundle or backup format.
In `pyproject.toml` only: add `apps.sync.services.carry -> apps.vault.replica` to the replica contract's
`ignore_imports` and "restore carry-over" to its name. `docs/` and `.claude/` are Claude's.
**Not in this plan (S7b)**: damaged, locked or missing database, `machine-name.txt`, `--folder`, asking by itself, the
new sync page line. An unreadable database keeps today's refusal.

## 0. A flaky canary test (its own change, `backend/tests/canary/scan.py`)
`snapshot_public` dumps JSON with escaped Vietnamese before `differential_masks` runs, so `Xong sau [0-9]+ giây` never
matches and an answer slower than 1 s fails the scan (CI, 2026-12-22). Dump with `ensure_ascii=False`. Test: a JSON
answer with "Xong sau 1 giây" and one with "Xong sau 0 giây" give the same snapshot content (split out a small
pure function if needed).

## 1. Reading the current database
- `adapters.py` `current_copy() -> Iterator[Path]` (context manager): the live file and its `-wal`, copied to a
  `_IDENTITY_TEMP_PREFIX` directory in the data dir; `offline_machine()` uses it when a WAL exists.
- `vault/replica.py`, no mode, ids and revs only (its importers are allow-listed):
  - `hidden_records() -> dict[tuple[str, UUID], Hidden]`, `Hidden(nsfw: bool, rev: UUID)`: every entry (trashed too) whose
    effective sensitivity is PRIVATE, and every row of a registered type with its private flag on. One or two queries
    per type (`sensitivity.public_entries`), no query per row. `record_hides` gains a way to list its entities.
  - `known_revs(entity, ids)`: from the outbox (rev, base_rev). `carry` adds those of `AppliedChange` and of the delete
    lists (`took`).
- `services/carry.py` `read_current() -> Current`: run while the ORM points at the copy of the current database. A frozen
  dataclass of plain values (no lazy queryset leaves it): hidden records; records with a waiting hide or an open conflict;
  each deleted record still absent (newest own tombstone or `sync.Tombstone`, the latter first as in `apply._here`): rev, took;
  known revs of every deleted or cascaded record; `ReceivedBundle` and `SeenBundle` rows of interest; for the
  other machines' bundles received and not given up, the records in `AppliedChange` and in open `Conflict`s by (machine,
  sequence); open asks; what the module hooks return.

## 2. Carrying over: `carry_over(current, *, now)`, one `transaction.atomic()`, on the caught-up copy
In this order. `last(m)` is the copy's `last_received_sequence(m)`.
1. Rule 1: each bundle of another machine received in `current`, not given up, number > `last(m)`: merge into the copy's
   `SeenBundle` (create with an empty digest): key → nsfw for each of its records hidden in `current`, key → False for
   each hideable one gone there. When it adds a hide to an existing row, `replaced=True`, or the same file read again would drop it.
2. Rule 2, for each saved-hide row of `current` (own rows too), by what the copy has at that number:
   - no row, another machine's, number > `last(m)`: as rule 1;
   - no row otherwise: a `ReceivedBundle` given up and applied now, the hides in `pending_hides`;
   - a waiting row: `pending_hides` merged, `taken_hides` too for the inherited ones;
   - an applied row: only the inherited or left ones (`pending_hides` of an applied row, `taken_hides` of a waiting one,
     `hides` of a `replaced` seen row), merged into its `pending_hides`.
   Then `enforce_pending_hides()`.
3. Rule 4: records deleted in `current`, present in the copy, not touched by a rule 1 bundle, whose copy rev is known in
   `current`. Delete when every `deleted_dependents` of the copy is absent in `current` with a known rev: a tombstone
   change with base = the copy's rev and rev = the known tombstone's rev, unsent, the record's earlier unsent changes left as they
   are (they form one chain); took = the known list merged with the copy's dependents; then `delete_received`. New
   `vault.services` helper beside `record_tombstone`; list it in `test_outbox_complete`. A protected link: try the others,
   then again until a pass deletes nothing. What is left, or has a rev never known: `apply_taken_hides` when hideable.
4. Rule 3: records hidden in `current`, present in the copy, not touched by a rule 1 bundle, where the copy is less
   hidden, or its hide only waits while the one in `current` did not; skip when `current`'s rev differs from the copy's and is among the
   copy's ancestors (`outbox_ancestors`, `AppliedChange`). Then `apply_taken_hides`.
5. Rule 5: each open ask (`asked_at` set, another machine): open in the copy from the lower number, `asked_in` null.
6. Rule 6: the functions the hooks returned.

`sync/hooks.py`: `register(..., carry_over)`: called on the current database, reads what the module keeps and returns the
function that adds it to the copy. Not guarded: an error stops the restore. `media` registers one: `MediaKey` rows
the copy lacks are added as they are, an existing one never replaced.

## 3. The restore (`services/backup.py`, the command)
- `_restore`, same machine only (name and id): before the catch-up, inside `current_copy()`: integrity check, `migrate`,
  `read_current()` under `restore_connection`. After a catch-up with nothing lost or waiting, in the same connection,
  `carry_over`. Any exception in either: log its type only, `BackupError` with the "Chưa giữ lại được…" text, nothing changed.
- `RestoreChoice` gains the machine's name and whether the current database was carried over. The command prints the
  spec's lines in order (first line, the `--give-up` line of today, "Mục đã ẩn…", "Dữ liệu hiện tại…"), then "Gõ yes để tiếp
  tục."; `--yes` prints the same without the last. No count, no id.

## Tests first (new `sync/tests/test_carry_over.py`; helpers of `test_restore.py` and `laptop.py`)
Through `services.restore_backup` unless said; "gone" = the peer file deleted after it was applied here.
- Rule 1: gone hide (NSFW, PRIVATE), gone delete, gone image hide → hidden after the restore, PUBLIC lists without it; not
  in the backup at all → hidden when the resend brings it unhidden; a conflict item of a gone bundle; two gone bundles, one without a hide:
  the next sync shows the missing number, askable. The laptop's resend (`gives_up`) → equal to the laptop, no open
  conflict, the `SeenBundle` rows gone. File still there → received normally, no `SeenBundle`. A gone given-up bundle → no row.
- Rule 2: each of the four cases above, own and other machine; NSFW over PRIVATE; the same file read again keeps the hide.
- Rule 3: every here × there (PUBLIC, PRIVATE by default, PRIVATE, NSFW) × same rev or an edit after: never less hidden
  than either, a change recorded only when something changed; an image; an unsent hide reaches the laptop with no
  conflict; a hide older than the copy's later unhide is not carried; a waiting hide in the copy with a final one there
  → a local change; waiting in both → none.
- Rule 4: unsent delete of an entry, a tag, an image → deleted, reaches the laptop as one tombstone with its took; edited then
  deleted, both unsent; a child moved to another parent since → both kept, parent hidden; protected parent and child both
  deleted; a rev never known → kept, hidden; trashed only → back out of the trash, unchanged sensitivity; empty
  current database of the same machine → nothing deleted; the peer deleted the same record → no conflict.
- Rules 5, 6: an open ask in either or both; a new key added, a different one kept; a raising hook, a failed migration
  → the fixed text, every file as before (as `_files` compares), no temporary directory left.
- `--give-up` with a hide in a lost own bundle → hidden, sent. An older-version current database (one migration
  back) is updated only in its copy. WAL content is seen. Another machine id → nothing carried.
- Command: the exact lines with and without `--yes`, no name, id or `CANARY-PRIVATE` in the output or logs.

**Checks**: `pytest -n 4 backend/apps/sync backend/apps/media backend/apps/vault backend/tests/test_outbox_complete.py
backend/tests/test_architecture.py backend/tests/test_owner_text.py`, `pytest -n 2 backend/tests/canary -k "sync or answers"`,
then the light `check.py` steps.
**Risks**: a delete that cascades to something alive; a hide that becomes a false conflict on the other machine; a
queryset evaluated on the wrong database; an existing restore test changed to pass (change only the printed text).
**The owner can use**: the restore command, whose lines now say what stays hidden and deleted.
**Done when** a hide whose file vanished is still there after a restore of an older backup, and the laptop's resend
settles it with no conflict.
