# pre9-6: restore proves, never guesses (S1 of `sync-safety.md`)

**Goal**: replaying this machine's own bundles after a restore uses revisions only, brings no
purged record back, and leaves the history a later "send again" needs.

**Read**: `docs/modules/sync.md` → "Catching up after a restore", Slice 8 → "Each record's
history" and "Lost on the way"; `docs/plans/sync-safety.md` → Fixes (first three).
**Approved**: no format change, no migration. If you need one, stop.

## 1. No clock in the rule table (`apps/sync/services/apply.py`, `transfer.py`)
- Remove `_covered_prefix`, `_Item.covered_ids`, `_Item.written_ms`, the `written_ms`
  parameters, the `mark_sent` in `_record_outcome`, and `_written_ms` in the stored conflict.
  `based_here` = the rev here is `item.base` or in `item.earlier`. (`recovered_ids`, at receipt,
  already marks the covered changes sent.)
- Keep: the `STALE` outcome from `outbox_ancestors`; the check that a bundle's `created_at` is
  a real time with an offset, else `CannotApply` (a small check, no value kept);
  `_check_held` drops an old `_written_ms` key from a stored conflict.
- `outbox_ancestors` (`apps/vault/replica.py`) needs only the revs now: return a set.
- `transfer._push`: `now=now`; remove the raised time. Remove what becomes unused.

## 2. A purge always travels (`apps/sync/records.py` → `pending_items`)
A record created and purged before a push is sent as a tombstone (`base_rev` null, the creation
and other revs in `earlier_revs`). A record gone with another (cascade, `record is None`) still
does not travel. The receiver skips a delete of a record it never had, as today.

## 3. A replayed change is recorded as sent (`_record_outcome`)
When an **own** item applies (in a bundle or on a retry), in the same transaction:
- one `SyncChange` with the item's entity, id, base, rev and operation, `sent_at=now`,
  `bundle=sequence`, through a new vault service beside `record_change` (for example
  `record_sent_change`), exported as the others are;
- `record_applied_change(machine=own, …)` with base, earlier and rev, as for a peer's item: a
  resend reads it for the record's history, and `recovery_push` never answers for the own name.

## Tests first (one line per rule; reuse the helpers of each file)
- `test_restore.py`: "older own bundle cannot overwrite a new local edit" also when the local
  change's id time is equal to, and earlier than, the bundle's time (build the ids or the
  bundle's `now`; do not patch the clock of other code). Must fail before the change.
- `test_restore.py`: created → backup → purged → push → restore: the record is not here, nothing
  is unsent, and the next sync sends no creation. Must fail before.
- `test_restore.py`: backup → create and edit X → push → restore → the other machine asks to send
  again from that bundle → the next own bundle carries X with every earlier rev. Must fail
  before. The same for a purge replayed after the restore (a tombstone is sent again).
- `test_restore.py` or `test_apply.py`: a held own item that applies on a retry is recorded too.
- `test_bundle.py`: `test_a_record_made_and_deleted_before_sending_travels_not_at_all` becomes
  "travels as a delete"; a cascaded child still does not travel.
- A peer that never had the record receives that delete: nothing changes, no conflict.
- A stored conflict with an old `_written_ms` key is still retried and can be resolved.
- Every existing test of `apps/sync` stays green; change one only where it states the old rule,
  and list it in your report.

**Checks**: `uv run pytest backend/apps/sync backend/tests/test_outbox.py
backend/tests/test_outbox_complete.py`, then `scripts/check.py --fast`. Known sandbox limit:
`test_refused_restore_leaves_every_file_untouched` cannot run there.
**Done when** the tests above pass and no clock value takes part in applying a change.
