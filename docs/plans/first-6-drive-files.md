# Plan: pictures deleted for good leave Google Drive too

**Goal**: some minutes after a picture, or an entry with pictures, is deleted for good (in the trash), its files are gone from `PV-Media` and from this machine; the other machine does the same once it knows of the delete.
Spec, read first: `docs/modules/media.md` → Deleted for good (all of it), Storage and encryption, How they are kept; `docs/modules/sync.md` → A delete says what it took. Every text word for word from there.
Approved by the owner (2026-12-29): the app deletes these files. No table, no migration, no change to the bundles, no new dependency.

## Code
**sync**: one read, offered through its services: which of these ids of one kind of record were deleted for good, `deleted_ids(entity, ids) -> set[UUID]`. An id counts when it is the record of a tombstone in `vault.SyncChange` (through `vault.internal`) or in `sync.Tombstone`, or stands in the `took` of either (read with `took_map`). It answers for given ids only and says nothing else.
**media**
- `adapters.py`: `names()` for the sync folder too, and `delete(rel)` for both homes. One shared, strict reading of a name: a month `YYYY-MM`, then `<uuid>.age` or `<uuid>.small.age`; whatever else lies there is never listed for deletion. `delete` takes only such a name, treats a missing file as done, and never removes a folder.
- `services/copies.py`: `delete_files_of_deleted()`: the names here and in the sync folder → their ids → without those that have a row (any row, trashed and NSFW too) → only those of `deleted_ids`. When nothing is left it ends without a further query.
  For each id: first the files in the sync folder, then the copies here; the copies stay when the folder's part failed. Just before an id's files go, the row is looked up once more. The folder not readable: nothing at all is deleted.
- It runs first in what `media` registers after an automatic sync (`apps.py`), before `keep_pictures`; one failing does not stop the other. `keep_pictures` itself stays as it is.
- The three questions of the trash page (an entry, a picture, everything) get the texts of this spec part. `vault` knows no Google Drive: the words come through `vault.trash_kinds` (the module that has files to lose adds them when it registers); an entry's question has them whether or not it has pictures. Without `media` registered the texts are those of today.

## Tests first
- `media/tests/test_deleted_files.py`: walk-throughs 1 to 4 with real files in the test folder. Precisely which files are left, in both homes, every time.
  Deleted: one picture; an entry purged with two; the trash emptied; both kinds of file. Kept: an entry or a single picture only in the trash, and restored; another entry's files; a file with no row and no delete (a picture whose record has not come yet); a deleted id that has a row again; `notes.txt`, `x.age`, a file in a folder not named as a month, a `.tmp` file, a folder with a file's name.
  The folder gone or unreadable: the copies here stay, and the next run finishes. One file that cannot be deleted: the others go, that id's copies stay, the log has the id and the error type and no path. Sync not on: nothing. A second run does nothing; no candidate: no query for deletes. A machine without a copy of its own still clears Drive.
- Two machines (`sync/tests`, the laptop helper): a delete here, applied there: its copies there go; a delete held there because something was added to the entry: every copy there stays; a restore from a backup made before the delete: after the own bundles are replayed the row is gone and nothing else was deleted.
- `deleted_ids`: from the outbox, sent or not; from a received tombstone; from `took` of both; another kind of record with the same id does not count; an empty question asks no query.
- Property test (hypothesis): for any mix of rows, files and deletes, a deleted file never belongs to a row, and always to a delete.
- Admin: the three texts of the trash page, word for word. `test_owner_text.py`, `test_architecture.py`, `test_outbox_complete.py` (the new service writes no record: its list with the reason) follow. The upload, opening and `test_copies.py` tests stay as they are.

## Checks to run
The tests of `media` and of the trash page in `vault`; in `backend/apps/sync/tests`: `test_delete_list.py`, `test_restore.py` and the file with the new tests; in `backend/tests`: the three named above; the canary scan with `-k "media"`; the light `check.py` steps.

## Done when
Every rule of the spec part has a passing test, and no way is left to delete a file whose image is not known as deleted. A behaviour the spec leaves open: stop and report.
