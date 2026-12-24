# S9 — Getting an old version back

**Goal.** The owner gets one record back as a backup has it, changed or deleted, without restoring everything.

**Read first.** `docs/modules/sync.md` → Getting an old version back (S9), Slice 5 (One resolution: the rule; What the page shows), Slice 6 (A backup); `docs/privacy.md`.

## Pieces
1. **Open a backup beside the app** (`services/backup.py`): `opened_backup(name, *, now)`, a context manager. Under `_one_backup_operation()`: unseal this machine's backup into a `pv-restore-` temporary folder, the checks of a restore (integrity, this machine, migrations known), migrate the copy when it is older, and yield inside `restore_connection`. What `_restore` does the same way moves into shared functions; no second copy of it. No catching up, no hook, no other write. Never inside a transaction of the live database.
2. **Compare** (`services/old_versions.py`, reads only):
   - `changed_since(name, *, now, entry_id=None) -> list[OldRecord]` (entity, id, kind label, name, gone or changed): the revs of every synced record type in the copy, then the same here; a record with another rev here or absent here. A child-only difference shows through its entry's rev. Names from the copy.
   - `old_version(name, entity, entity_id, *, now) -> OldVersion | None`: both versions as the comparison rows of the conflict page, the rev here, what comes back with it by kind, what cannot, and the links that would be emptied. The comparison functions of `sync/selectors.py` are reused, not copied; the name of a linked record that is gone here comes from the copy.
3. **Take back** (`services/old_versions.py`): `take_back(name, entity, entity_id, *, seen, mode, now)`. Read the record and its dependents in the copy, leave it, then one transaction here:
   - refused unless `mode` is PRIVATE, the rev here is the one seen, no conflict is open on the record, and, with a machine set up, no delete of it waits to be sent;
   - write with `prepare_received` / `without_links` / `write_chosen` and a new rev; record the change based on the rev here, or on the delete's (`local_rev`, then `sync.Tombstone`, whose row goes, as `_finish` does);
   - a deleted entry: `deleted_dependents` read in the copy, those absent here, in an order in which their links exist; each with a new rev and no base when its delete travelled inside the entry's (as `resend_dependents`), else based on its own tombstone. One whose other end is gone is left out;
   - a clash → the fixed text, nothing written.
   Texts are fixed and hold no value; logs hold ids only; locals are hidden from error reports, as in `resolve.py`.
4. **Admin pages** (`sync/admin.py`, templates): backups → list (search in a POST body, never in the address) → record → POST take back → message with a link to the entry. `request_mode(request)` must be PRIVATE, else the PIN page. Addresses carry the backup's name, the record kind and the id only. A link on entry change pages, with the PIN only.

## Tests first
- Compare: changed, trashed since, gone, new here (not listed), unchanged (not listed), a tag, a credit; an older backup that needs a migration; the live file is byte-identical and no temporary folder is left, also after an error.
- Take back: every synced record type, changed → equal to the backup's record but for its rev; gone → the same; an entry with credits, relationships, names, tags, pictures, a collection place; one end gone → left out and named; a nullable link emptied; a required one refused; a clash refused with nothing written.
- With the test laptop, both ways round: the change applies there without a conflict, for a changed record, a purged entry with its dependents, a record deleted on the other machine, and one never sent.
- Refusals: stale rev, open conflict, a delete not sent (with a machine; without one it works).
- Privacy: every page and the POST without the PIN; the canary scan knows the pages, with a positive control; NSFW names in no address, log or message of a page without the PIN.

Run the tests of `sync`, `vault`, `media` and `backend/tests`, then lint, format, types, imports, messages.

**Ask-first**: none (no format, migration or privacy rule changes; PIN only is the approved design). **Done when** the tests pass. **Never** run with the real settings or data dir.
