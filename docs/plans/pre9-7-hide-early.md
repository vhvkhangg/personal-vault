# pre9-7: hide as soon as it is readable (S2 of `sync-safety.md`)

**Goal**: when a file of the other machine that can be read says a record is hidden or deleted,
this machine hides it at once, even while that file waits or a file before it is missing.

**Read**: `docs/modules/sync.md` → Slice 4 "One item: the rule" and "Held back", Slice 7 items 2–3,
Slice 8 "Hides are never lost by giving up"; `docs/privacy.md`. **Approved**: the stricter hides
(owner, 2026-12-21) and one additive migration. No bundle format change.

## 1. A waiting delete hides (`apps/sync/services/apply.py` → `verified_hides`)
- A checked **tombstone** of an entry, or of a record type with its own private flag
  (`record_hides.hide_for`: images), counts as a PRIVATE hide (`False` in the map; an NSFW hide of
  the same record stays NSFW). Other record types: nothing, as today.
- Only for the **other** machine's bundles. The own given-up files read during a restore keep
  today's rule: a local hide there would turn the peer's send-back of the delete into a
  conflict. Say it in the code (two small functions or a filter at the caller, no flag parameter).
- Nothing else changes: when the delete applies the record goes; when it conflicts the record is
  hidden already (slice 4); the unhide guard refuses meanwhile with its usual text.

## 2. Hides after a gap (`apps/sync/services/transfer.py` → `_pull_machine`)
- New local model `SeenHides` in `apps/sync/models.py`, "lệnh ẩn đọc trước": `machine`, `sequence`
  (unique together), `hides` (JSON, as `ReceivedBundle.pending_hides`). Not synced (list it in
  `test_outbox_complete.py` with the reason), not in admin menus. It is **never** a receipt:
  `last_received_sequence` must not see it.
- In the scan past a gap or an unreadable file, each later readable file of the other machine that is
  not received (today: `continue`) saves its `verified_hides` in that table and enforces them, in one
  transaction. A file already saved is not checked again (its content never changes).
- They act as waiting hides everywhere those do: `enforce_pending_hides`,
  `selectors.pending_record_hide`, `lost._has_provisional_hide`. Give these one shared way to read
  "all waiting hides" instead of a second copy of the query.
- They end in the same transaction as what replaces them: a receipt of that number merges them into
  the row's `pending_hides`; `give_up_received` returns those of its range with the others (so
  they move to the bundle that gives up). A file that vanishes afterwards changes nothing.

## Tests first (use the test laptop and the helpers of `test_apply.py`, `test_lost.py`)
- A valid delete of a PUBLIC entry beside a refused item: hidden in PUBLIC mode while the bundle
  waits; the same for an image (it also stops being the main one); a tag's delete hides nothing.
- That bundle's file vanishes: still hidden. Given up and sent again: the delete applies, no
  conflict, no hide left behind on a live record.
- A clean delete in a bundle that applies at once: gone, no conflict, no leftover waiting hide.
- Delete, then the same record restored on the other machine in the next bundle: it comes back with
  the other machine's own sensitivity.
- Restore `--give-up` with a delete in a readable given-up own file: today's result, unchanged.
- Bundle 2 missing, 3 hides a PUBLIC entry (PRIVATE; then NSFW; then a delete; then an image's flag):
  hidden at that pull; the highest receipt stays 1; the problem line still says "gói số 2".
- Then: 2 arrives → 2 and 3 apply, no conflict, `SeenHides` empty. Or: 3 vanishes, still hidden.
  Or: given up and sent again → hidden until the resend applies, then the sender's version counts.
- An unhide here is refused while such a hide waits, and works after it ended.
- An unreadable file 2 (damaged) behaves as a missing one. A bad file 3 is skipped without an error.
- Two pulls in a row give the same rows; the second does not check file 3 again.
- Migration forward and back. The canary stays green.

**Checks**: `uv run pytest backend/apps/sync backend/apps/media/tests backend/tests/test_outbox_complete.py`,
then `scripts/check.py --fast`. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** the tests pass and every place that reads waiting hides goes through one function.
