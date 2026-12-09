# Plan 5.7 — The open items of the slice 6 review

Spec: [modules/sync.md → Slice 7](../modules/sync.md). Owner approved 2026-12-09.
Slice 6's catching-up rules (same spec → Slice 6 → Catching up after a restore) are the
background; read them first.

## Goal
Four fixes, the restore bug first: a restore that refuses after two conflicts on one
record were resolved between the backup and the restore; a silent refused unhide; peer
hides saved at receipt; one missing test. Nothing new for the owner to click; the
existing restore, sync and sensitivity edit behave better.

## Approved ask-first items
None needed: no migration (`ReceivedBundle.pending_hides` already exists), no
dependency, no format change, no privacy rule change (item 2 only changes the answer,
item 3 keeps hides longer).

## Files and functions
1. **Restore bug** — `apps/sync/services/apply.py`
   - Today `_apply_bundle` returns `_BundleOutcome.WAITING` both for the shared-slot
     rollback (`protected` items in conflict) and, via `_apply_waiting`, for
     `CannotApply`/`DatabaseError`. Give the slot case its own outcome
     (`_BundleOutcome.HELD_FOR_SLOT`) so the two can be told apart; the problem shown in
     admin stays `CANNOT_APPLY` for both, as today.
   - Split the body of `_apply_bundle` so the shared-slot protection can be left out:
     two thin functions (for example `_apply_bundle` and `_apply_bundle_taking_slot`)
     over one shared body. No boolean flag parameter (`coding-principles.md`).
   - `apply_received`: when a full round of `_apply_waiting` applies nothing and this
     machine's lowest waiting own bundle was `HELD_FOR_SLOT`, apply that one bundle
     through the taking-slot path (its conflicting items go through `_record_outcome`,
     which updates the open conflict to the newer own item; the record here is not
     written), then resume the normal rounds. Each own bundle takes this path at most
     once per `apply_received` call, so the loop ends. Only own bundles; peer bundles
     never take it.
   - No change in `transfer.py` is expected: `restore_catchup` returns the own bundles
     still waiting, which is now empty in this scenario.
2. **Refused unhide** — `apps/vault/services/entries.py`
   - New `UnhideWaitsForHide(VaultError)`, `public_message = "Mục này đang chờ lệnh ẩn
     từ máy kia: đồng bộ xong rồi thử lại."`.
   - In `set_sensitivity`, after the waiting hide is looked up: if it would change the
     requested `(override, nsfw)`, raise it before any write. A request the waiting
     hide does not change goes on as today. The admin and API already show a
     `VaultError`'s message (check the admin path shows it; add the same handling the
     admin uses for other `VaultError`s if it does not).
3. **Hides saved at receipt** — `apps/sync/services/transfer.py`
   - `_record_receipt`: for a peer bundle, store `verified_hides(opened)` in the new
     row's `pending_hides` in the same transaction. Apply already clears it
     (`pending_hides={}` with `applied_at`), and `enforce_pending_hides` and the unhide
     guard (`selectors.pending_entry_hide`) already read it.
   - If the in-memory `peer_hides` (`_Session.peer_hides`, the `apply_received` and
     `_hide_from_waiting` parameters) is then redundant, remove it (simplest complete
     change); keep it only if a test shows a case the saved row does not cover, and say
     which in the report.
   - Update the `ReceivedBundle.pending_hides` comment (saved at receipt, cleared on
     apply). No migration: a comment is not a field change (check `makemigrations
     --check`).
4. **Missing test** — `apps/sync/tests/test_restore.py` only.

## Tests to write first
- `test_restore.py`, item 1, through `restore_backup` (the `restore_files` fixture and
  the test laptop). X at rev b on both machines; desktop backup. Desktop edits X (h1),
  sync → own bundle s+1. Laptop L1: X p (base b); desktop sync → conflict, "Giữ bản máy
  này" → k (base p), sync → s+2. Laptop L2: X q (base p); desktop sync → conflict (here
  k), keep → m (base q), sync → s+3. Restore the backup: s+1 applies h1; s+2's k is held
  (waits for p); L1's p and L2's q conflict with the held own k without continuing it,
  so they are skipped; s+3 waits for the slot for ever. Before the fix: the restore
  refuses with s+3. After: the restore finishes; X here is h1; X has one open conflict
  whose incoming rev is m; a later laptop bundle applies. If the test fails in another
  way than "s+3 still waiting", stop and report it: the trace may be wrong.
- `apps/vault/tests` (next to the existing `set_sensitivity` tests), item 2, with the
  pending-hide hook registered as in the app: a PRIVATE hide waits, PUBLIC asked →
  raises; an NSFW hide waits, `nsfw=False` asked with override PRIVATE → raises; in
  both, the entry's rev, fields and the outbox are unchanged. A PRIVATE hide waits and
  NSFW asked → allowed (the hide does not change it).
- `test_restore.py` or `test_pull.py`, item 3: receive a peer bundle carrying a hide
  (pull only), simulate a crash (new session, no apply), delete the file, sync again:
  the entry stays hidden in PUBLIC mode, the problem shows, and an unhide is refused
  with the item 2 error.
- `test_restore.py`, item 4: a peer change conflicting with a held own change it does
  not continue is skipped (its hide applied), and the next two peer bundles apply.
- Every existing sync and vault test stays green; the canary stays green.

## Risks
- Item 1 touches the most delicate code in the project. Keep the change to the new
  outcome, the split and the one extra step in `apply_received`; do not restructure
  `_decide` or `retry_held`.
- Item 3 makes a received bundle's hides apply as soon as any later apply transaction
  runs `enforce_pending_hides`, slightly earlier than today. That is the intended "a
  hide wins at once"; a test that relied on the later timing should be read, not
  loosened.

## Done when
- The four tests above fail before the change and pass after it.
- `uv run python scripts/check.py` passes (full gate).
- Items 2 and 3 touch the hide rule: Claude runs `/privacy-audit` and the
  `privacy-reviewer` agent in `/review`.
- One commit per item (or one for 1 and one for 2–4), messages in English.
