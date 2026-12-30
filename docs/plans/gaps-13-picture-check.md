# Plan: "Kiểm tra ảnh"

**Goal**: one page that finds pictures missing or damaged here or on Google Drive, and mends what a good copy can mend.
Spec, read first: `docs/modules/small-gaps.md` → 4. Pictures → "Kiểm tra ảnh", API, Texts ("Thorough check running"), Privacy; `docs/modules/media.md` → S6b (Rules, Code), "Deleted for good". No model, no migration, no dependency. This is the only code that replaces a file in `PV-Media`: written with care, reviewed twice, by two models.

## Words
Home = this machine (`adapters.local_pictures()`) or Google Drive (`adapters.media_folder()`). A file is **good** when `copies.open_checked` takes it: it opens, and an original has its `sha256`. A file of 0 bytes, or that does not open, is damaged.

## Looking (`media/services/check.py`)
- `quick_look(*, mode) -> Look`: the names **with sizes** of both homes, one pass over each (`_picture_names` gives names today: a sibling that also gives sizes, by the same strict rule), beside the rows of the mode. It opens nothing on Drive. Where both homes have a file and the sizes differ, or one is 0 bytes, the copy **here** is opened to tell which is wrong.
- Rows: `every_image` narrowed to what the mode shows: PUBLIC only pictures of normal entries (a new selector; `every_image` answers PUBLIC with none and stays). Trashed pictures and those of trashed entries are looked at, marked "(trong thùng rác)".
- One line per file, state by the spec's table. A picture less than a day old with no file in either home: "Ảnh mới, có thể Google Drive chưa tải xong. Chờ một lát rồi mở lại trang này." and never the advice to delete it.
- The page: the count of each state, then the lines, worst first (no good copy, missing or damaged on Drive, damaged here, not here yet), by entry name; the first 200, then "Còn {n} dòng nữa."
- No folder, sync not on, folder gone or unreadable: the messages of `media.md` above the page; then only this machine is looked at, nothing is called missing on Drive, and "Sửa" is not offered.

## The long work
- One worker at a time for "Kiểm tra kỹ" and "Sửa", a daemon thread as in `assistant/vectors.py`, its progress and result in memory, started after the request's transaction; database connections closed at its end; an unexpected error ends it with "Việc kiểm tra dừng giữa chừng. Bấm lại để làm tiếp." and is logged by type. A second start: the spec's text (409 in the API).
- **Thorough**: opens every file kept here. The result keeps ids only and always covers all pictures; the page of each mode shows its part, counts and progress included: without the PIN "Đang kiểm tra…" has no number.
- **Repair** `repair(*, mode)`: only what this mode shows, line by line; it looks again at each file at that moment, and never trusts the page:
  1. Drive lacks it and the one here is good → `write_new`.
  2. Drive has it, but it is **read and does not open**, and the one here is good → replace. A file on Drive that opens is never replaced; then the copy here follows Drive's.
  3. Here it is missing or damaged, and Drive's is good → `keep` (its rule for room).
  4. Neither good: nothing is written.
- Writing on Drive: inside `sync.using_folder()`, one file at a time, so "Đổi thư mục" waits at most for one. Just before: the row still exists (a picture deleted for good meanwhile must not come back), the folder is the one chosen now, `base_dir()` answers. New `MediaFolder.replace(rel, data)`: strict name, no link, no folder, temporary name then rename, never a new sync folder. The bytes are the sealed ones of the good copy, unchanged.
- After it: "Đã sửa 12 ảnh. 2 ảnh chưa sửa được." and the page is looked at anew. No room: the message of `media.md`.
- Nothing here deletes a file.

## Page and API
- `admin/media/media/check/`, a button "Kiểm tra ảnh" on the list of pictures; permission to change pictures; the buttons are POST forms; opening it does not start the thorough one. While the worker runs, the page asks `GET /api/media/check` every 2 s (this must not refresh the PIN's 10 minutes: as the other polling addresses) and loads again at the end.
- `GET /api/media/check` (`{state, checked, total, counts, lines}`, `lines` with the picture's id, entry id, home, kind of file, state), `POST /api/media/check`, `POST /api/media/repair` (202). Under `/api/nsfw/` only NSFW pictures. `check` must not be taken for `/api/media/{id}`.

## Tests first
- A table: here (none, good, damaged, 0 bytes, another size) × Drive (the same) × original or small → state, repairable, and the bytes in both homes after a repair. Good files keep their bytes and their time.
- The quick look opens no file on Drive (a folder that fails on `read`), in every case.
- Between looking and writing: the picture deleted for good, the folder changed or gone, Drive's file mended by the other machine; the worker stopped by an error at each step; a full disk; a write that fails leaves the old file whole.
- Two starts at once; repair while the thorough one runs; delete in the trash during a repair, then `delete_files_of_deleted`: the files go.
- Names that are no picture, a link, a folder with a picture's name: never read, never written.
- Modes: counts, lines, progress, result and repair of a PUBLIC page say and do nothing about an NSFW picture; the PIN ends while the worker runs; canary for the page and the three addresses.
- Each text of the spec's table; nothing wrong; no pictures at all; 201 lines; 3,000 pictures with a fixed number of queries.

## Checks to run
`backend/apps/{media,sync}/tests`, `backend/tests/test_architecture.py`, `test_owner_text.py`; the canary scan with `-k media`; the light `check.py` steps.

## Done when
A file deleted from the try folder's `PV-Media` shows on the page and is back after "Sửa những ảnh sửa được". A behaviour the spec leaves open: stop and report.
