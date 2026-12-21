# pre9-7: hide as soon as it is readable (S2 of `sync-safety.md`)

**Goal**: when a file of the other machine that can be read says a record is hidden or deleted,
this machine hides it at once, even while that file waits or a file before it is missing.

**Read**: `docs/modules/sync.md` → Slice 7 "Hides read ahead" (the rules of this plan), "The four
items" 2–3; Slice 4 "One item: the rule", "Held back"; Slice 8 "Lost on the way", "Hides are never
lost by giving up"; `docs/privacy.md`. **Approved**: the stricter hides (owner, 2026-12-21) and one
additive migration. No bundle format change.

## 1. A waiting delete hides (`services/apply.py` → `verified_hides`)
- A checked tombstone of `ENTRY_ENTITY`, or of a type `record_hides.hide_for` knows, adds a PRIVATE
  hide (`False`; an NSFW hide of the same record stays NSFW). Other types: nothing, as today.
- Only for the other machine's bundles. Both places that read our own files keep today's result: the
  scan of waiting rows in `apply.py` and `restore_catchup_giving_up` in `transfer.py`. Two small
  functions or a filter at the caller, no flag parameter; one comment with the reason.

## 2. The model (`models.py`, migration 0015)
`SeenBundle`, "gói đọc trước": `machine`, `sequence` (unique together), `digest` (SHA-256 of the
file's bytes, hex), `gives_up` (null), `hides` (JSON, like `pending_hides`). Not synced: list it in
`NOT_SYNCED` and `test_outbox_complete.py` with the reason. No admin menu. `last_received_sequence`
never sees it.

## 3. Reading ahead (`services/transfer.py`)
- One function saves what an opened file says, in one transaction that first checks the number has no
  receipt (another process may have just received it): new digest and `gives_up`, hides **added** to
  the saved ones (NSFW wins), then `enforce_pending_hides`. A row is kept even without hides.
- `_pull_machine`, a number after the gap: read the bytes; when the saved digest is the same and the
  saved `gives_up` does not close the gap, go on without opening it. Otherwise open it as today;
  when it does not close the gap, save it. Unreadable: skipped, nothing saved. Own files: as today.
- `_pull_machine`, `_passphrase_matches` false: keep today's problem and result, but first read ahead
  this machine's unreceived files, in order, stopping at the first that does not open.
- `services/push.py` `_sync_now`: when delivering or pushing raises one of the listed errors after
  the session was opened, read ahead the same way for every other machine, then raise the same error
  (an error while reading ahead never replaces it).
- After the loop, not stuck, other machine: a `SeenBundle` at or after the next number means a bundle
  is missing → problem GAP at the next number, not deleted.

## 4. Their life
- `_record_receipt`: a row of that number is merged into the new receipt's `pending_hides` and
  deleted, in the same transaction.
- `give_up_received`: rows of its range are merged into the hides it returns, and deleted.
- `enforce_pending_hides`, `selectors.pending_record_hide` and `lost._has_provisional_hide` read both
  tables through shared functions in `apps/sync/selectors.py` (one for a single record, one for all
  waiting hides); no second copy of the query. Hides kept on an **applied** receipt for an absent
  record keep their own path.

## Tests first (test laptop, helpers of `test_apply.py`, `test_lost.py`)
- A valid delete of a PUBLIC entry beside a refused item: hidden in PUBLIC mode while the bundle
  waits; the same for an image (no longer the main one); a tag's delete hides nothing. The file
  vanishes: still hidden. Then a conflict instead of a delete, resolved each way.
- A clean delete: gone, no conflict, no waiting hide left. Delete in 2, the record back in 3: it has
  the other machine's own sensitivity.
- Restore `--give-up` with a delete in a readable given-up own file: today's result.
- 2 missing, 3 hides a PUBLIC entry (PRIVATE, NSFW, a delete, an image's flag): hidden at that pull;
  highest receipt still 1; the problem says "gói số 2". Its images, links and search result are gone
  in PUBLIC mode too (one test).
- Then: 2 arrives → both apply, no conflict, `SeenBundle` empty. Or 3 vanishes → still hidden; then 2
  arrives → problem "gói số 3" with an ask, and the resend ends it. Or given up and sent again →
  hidden until the resend applies, then the sender's version counts.
- The record arrives (in 2) after its hide was seen (in 3): never visible in PUBLIC mode in between.
- 3 replaced by another valid 3 that hides B instead of A: A and B are hidden.
- Damaged 2 behaves as a missing one; a bad 3 is skipped without an error.
- The second pull opens no file again (count the openings), and still finds a new file 4 whose
  `gives_up` closes the gap.
- Identity file damaged, bundle 2 hides: hidden, problem as today; with another passphrase only one
  bundle is tried. The folder refuses writes: hidden, the same error raised.
- A receipt that appears between reading and saving leaves no `SeenBundle` row.
- An unhide here is refused while such a hide waits, and works after it ended.
- Migration forward and back. The canary stays green.

**Checks**: `uv run pytest -n 4 backend/apps/sync backend/apps/media/tests backend/tests/test_outbox_complete.py`,
then `scripts/check.py --fast`. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** the tests pass and every place that reads waiting hides uses the shared functions.
