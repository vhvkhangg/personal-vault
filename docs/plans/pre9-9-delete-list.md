# pre9-9: a delete says what it took with it (S3 of `sync-safety.md`, C1)

**Goal**: deleting a record on one machine never silently deletes something attached to it that only
the other machine has (an image added there meanwhile). That delete waits for the owner instead.

**Read**: `docs/modules/sync.md` → Slice 4 "A delete says what it took" (the rules of this plan),
"One item: the rule", "Held back"; Slice 5 "One resolution: the rule"; Slice 2 "What a bundle holds".
**Approved** (owner, 2026-12-21): the bundle format change and two additive migrations.

## 1. Remember it at the delete
- `vault.SyncChange.took` (JSON, null; "thứ bị xóa theo"): on a tombstone, `[{entity, id, rev}]` of the
  records deleted with it (`dependents()` with `gone_there`), read **before** the row is deleted. Ids and
  revs only. `delete_record` and `record_tombstone` fill it, so every delete has it.
- The reading half of `dependents()` moves out of `vault/replica.py` to where `vault.services` may
  import it (`import-linter` decides; the allow-list of `replica` stays). It may not run a query per row,
  and the list never reads links that are only emptied (a tag on 10 000 entries costs nothing).
- `sync.Tombstone.took`: filled when a received delete is applied: what it took here plus its own list.
- A resolution that deletes: `take_there` reads the list before deleting; `keep_here` of an absent
  record reuses the list of the delete that made it absent (the tombstone whose rev is the rev here:
  outbox, else `sync.Tombstone`; else empty).

## 2. The bundle (`bundle.py`, `records.py`)
- An item gets the key `took`: null for an upsert, `[{entity, id, revs}]` for a tombstone. `revs` = the
  saved rev plus every rev this machine knows of that record (outbox, `AppliedChange`), read in batches
  when the item is built. Push, resend and send-back use the list of the tombstone at the item's `rev`,
  never an older one (`sync.Tombstone` before the outbox, as `_here` does); revs received in a list are
  kept and sent on. `VERSION` becomes 3.
- `_check` validates it (a synced entity's exact name, ids, revs; an upsert with a list or a tombstone
  without one is refused). `_check_held` fills it for conflicts stored before.

## 3. Applying a delete (`services/apply.py`)
- Just before `delete_received` in `_write_all`: a record it would delete here is **new here** when the
  list does not hold it at its rev here. In our own bundles (a restore's replay) it must also have an
  outbox change at that rev that is unsent or was sent in a later bundle than this one.
- Something new here: as a clash (tried once more after every other item, then held), with the new kind
  `ConflictKind.DELETED_WITH_NEW`, "máy kia đã xóa, máy này có thêm thứ gắn với nó". Nothing is deleted;
  the entry or image is hidden as for any delete in a conflict. `_retry_pass` tries it again already.
- Where `DELETED_THERE` has its own rule when a conflict closes (`resend_dependents`), so has this kind.
- A tombstone applied or skipped closes the open `MISSING_LINK` and `NEVER_HERE` conflicts of the
  records in its list whose held rev is in their `revs` (`RESOLVED_THERE`).

## 4. A link to a record deleted here (`_hold_missing_links`)
- An incoming record whose missing links all name records **deleted here** (`_deleted_here`) is written
  with those links emptied when they are links a delete only empties (`without_links`); its rev stays the
  incoming one. When the record itself would go with it, or another link is missing: held, as today.
  Not for our own bundles: a restore's replay holds the record until the other machine's bundles came.
- `vault.services.delete_tag` no longer stamps the entries that had the tag (it made "cả hai máy cùng
  sửa" for each one edited there): it only updates their search rows. Update the tests that say so.

## 5. The conflict page (`selectors.conflict_detail`, `resolve.Seen`, `admin`)
- For a delete: the new-here records counted by type in the owner's words ("Ảnh: 1 · Quan hệ: 2"), read
  now: "Xóa mục này sẽ xóa cả những thứ chỉ máy này có: …", on the page and the confirmation. PRIVATE only,
  no names. `Seen` also carries a digest of that set (entity, id, rev): changed since → the stale answer.

## Tests first (test laptop; helpers of `test_apply.py`, `test_resolve.py`, `test_records.py`)
- The laptop deletes a story; an image was added to it here (unsent; sent but not received there; edited
  here, both knew it): held, nothing deleted, story hidden in PUBLIC mode. Keep: both on both machines, no
  conflict left on either. Take: gone on both, the laptop's held image closed (both kinds). Or the owner
  deletes the image by hand: the held delete applies at the next sync.
- An image both know: applies as today. Edited on the laptop before the delete, never pushed: applies.
- In one bundle, applied without a hold: the image deleted, then the story; the story's item first; the
  image moved to another entry; both people of a relationship deleted, in either order.
- A tag deleted on the laptop: an entry edited here, and one tagged only here: no conflict on either
  machine, both keep the edit and lose the tag. An account given a holder deleted there: the same.
- Restore of a backup made after a tag's delete, when the other machine had kept the tag and we then tagged
  an entry: after the replay and the next sync both machines have the entry with the tag (holder too).
- Two deletes of one record with different lists: a resend and a send-back carry the current one.
- Restore: the laptop had deleted the image, and we the story, after the backup → goes through. A backup
  between adding an image and deleting the story, image never sent → goes through, nothing sent again. An
  image added after the restore, unsent or already sent, while our own delete waits → held.
- The confirmation page after another image was added, edited or swapped (same count): stale.
- Version 2 is refused as "gói lạ"; malformed lists are refused; no list in a log.
- Deleting a record that took 300 others uses a bounded number of queries, at the delete and at the push.
- Migrations forward and back. The canary and `test_outbox_complete.py` stay green.

**Checks**: `uv run pytest -n 4 backend/apps/sync backend/apps/vault backend/apps/people backend/apps/media backend/tests/test_outbox_complete.py backend/tests/test_architecture.py`,
then `scripts/check.py --fast`. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** the tests pass and no path writes a tombstone without its list.
