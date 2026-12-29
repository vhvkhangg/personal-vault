# Plan: a deleted picture goes to the trash first

**Goal**: deleting a picture moves it to "Thùng rác"; there it is restored or deleted for good.
Spec, read first: `docs/modules/media.md` → In the trash (all of it; every text word for word), Models, Use cases, Reads; `docs/modules/vault.md` → Slice 6 → The page "Thùng rác".
Approved by the owner (2026-12-29): the trash for pictures, its column (a migration that only adds) and that it travels in the sync bundles. No new dependency. The files are not touched here: that is the next plan.

## Code
**media**
- `models.py`: `Media.deleted_at`, null, indexed; a check: a trashed picture is not the main one. One migration that only adds.
- `selectors.py`: `media_rows` leaves the trashed out, so `list_media`, `get_media`, `main_image`, `has_picture` and the admin list follow. New: the trashed rows of live entries this mode sees, newest first; one of them by id. `every_image` keeps all (the copies of trashed pictures are still kept).
- `services/pictures.py`: `delete_media` goes; `trash_media`, `restore_media`, `purge_media` as in the spec, each through `vault.save_record` / `vault.delete_record`; `purge_media` only for one in the trash. `add_media`: the same picture in the trash → `PictureInTrash` with its text (before anything is sealed, and again when the database refuses).
  `read_picture(small=True)` also finds a trashed picture of a live entry; the original does not.
- `apps.py`: the kind "Ảnh" in `vault.trash_kinds`. `api.py`, `schemas.py`: the addresses of the spec; `/api/trash/empty` empties the registered kinds, not only entries (its answer stays 204 without a count). The same route serves `/api/nsfw/trash/empty`: `TrashKind.empty` gets `only_nsfw`, and the section's call deletes only NSFW entries and pictures of NSFW entries.
  The question about a story watches its pictures too (they go with it); a test says so.
  `TrashLine` gets an optional address of the small picture, built for the page's mode.
- `admin.py`: Xóa on the page and in the list moves to the trash, with the spec's questions and message; it is no longer a deletion for good, so the texts of `StaleDeleteMixin` do not appear here.
**elsewhere**: whatever reads `Media` outside `media` (`people/models.py`, `sync`, `vault/selectors/outbox.py`, `location/admin.py`, `assistant/evaluation.py`): check that a trashed picture shows nowhere, and name in the answer what was found. The conflict page and "Bản cũ" show the new field with its label and a readable time.

## Tests first
- `media/tests/test_trash.py`: walk-throughs 1 and 2; every read without the trashed picture; the main one trashed (no other promoted), restored with and without a new main one; the same picture added again (the text, no file written); trashing twice, restoring a live one, deleting a live one for good: 404.
  Its entry trashed, restored, deleted, with one live picture and one trashed before: exactly as the spec says. The files on disk and in the sync folder are the same after trash, restore and purge.
- `vault/tests/test_visibility` style over every combination: entry live or trashed, NSFW or not, picture live or trashed, both modes, for: list, detail, small, original, trash list, restore, purge.
- The trash page: pictures and entries merged by time, the small picture shown, "Dọn thùng rác" takes both, a hidden one stays without a hint. `/api/nsfw/trash/empty` keeps every normal entry and picture; `/api/trash/empty` keeps every NSFW one.
- Sync: trash, restore and purge travel; one machine trashes while the other makes it the main one: a conflict that can be settled either way without an error (a mixed version that is both is refused with a text); a picture of the other machine for an entry that has the same picture in the trash here: as the existing test for a doubled picture expects.
- `test_migrations.py`: a picture before stays live and main. Canary: a trashed picture of a normal and of an NSFW entry, probes for the new addresses, writes included; `test_owner_text.py`, `test_architecture.py`, `test_outbox_complete.py` follow.

## Checks to run
The tests of `media`, `location`, `vault/tests/test_trash*.py`; in `backend/apps/sync/tests`: `test_round_trip.py`, `test_pick_fields.py`, `test_resolve.py`, `test_delete_list.py`, `test_comparison.py`; in `backend/tests`: the four named above; the canary scan with `-k "media or trash"`; the light `check.py` steps.

## Done when
Every rule of the spec part has a passing test and no read of pictures shows a trashed one. No existing migration is changed. A behaviour the spec leaves open: stop and report.
