# Media (`media`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 7 slice 3
([roadmap.md](../roadmap.md) → Phase 7). Built on the vault core (entries, visibility,
records with their own `rev`: [vault.md](vault.md)) and the sync key and folder
([sync.md](sync.md) → Slices 2–3).

## Purpose
Images (Ảnh) attached to an entry: a story's or film's poster, a person's or account's
avatar, a collection's cover, later a place's photos (`location`, slice 4). The files
live in the Google Drive for desktop folder, so both machines get them through Drive; the
database keeps one row per image (its entry, main or not, private or not, size) and that
row travels in the sync bundles like any record.

## NSFW
A picture has no mark of its own: it shows when its entry does. An image whose entry this machine
does not have yet (a bundle ahead of its entry) is held by sync and never shown. Rules: [privacy.md](../privacy.md).

## How the owner uses it (admin)
Images are added on the separate "Ảnh" page (owner, 2026-12-14); on each entry's own page
with the UI (Phase 9).
1. **Thêm poster.** Ảnh → Thêm. Mục `Truyện A (Truyện)`; Tệp ảnh: `poster.jpg` (2,4 MB);
   Lưu → back on the list with "Đã thêm 1 ảnh."; the row shows the small picture, Mục
   "Truyện A (Truyện)", Ảnh chính ✓, Kích thước "1200 × 1800", Ngày thêm
   "14/12/2026 10:05". It was the entry's first image, so it became the main one.
2. **Thêm nhiều ảnh một lần.** Ảnh → Thêm, Mục `Phim B (Phim)`, three files chosen at
   once → "Đã thêm 3 ảnh."; the first one becomes Ảnh chính because the film had none.
3. **Đổi ảnh chính, xóa.** The owner opens the second still, ticks Ảnh chính, saves →
   it is the main one and the first is not. Deleting the first (Xóa, then Django's confirm page) removes it from every
   list; the film keeps its other stills.
4. **Ảnh của mục NSFW.** `Truyện D` is NSFW. Without the PIN its images are
   absent: the image list of the entry, the picture and its small picture answer 404,
   exactly as for a random id.
5. **Mục vào thùng rác.** Trashing `Truyện A` hides its poster everywhere; restoring it
   brings the poster back, still the main one; purging the story removes its image rows.
6. **Không nhận được.** Nothing of the upload is saved when any file fails, and the form
   shows the file's name with the message:
   - a `.pdf`, or a file renamed to `.jpg` that is not a picture: "Tệp này không phải ảnh
     JPG, PNG, WebP hoặc GIF.";
   - a 40 MB photo: "Ảnh lớn quá 30 MB."; a 9000 × 9000 picture: "Ảnh quá lớn: tối đa
     64 megapixel.";
   - a damaged picture that does not open fully: "Ảnh bị hỏng, không mở được.";
   - the same picture already on the entry, or twice in one upload: "Ảnh này đã có trong
     mục.";
   - no file: "Chọn ít nhất một ảnh."; more than 10 files or more than 200 MB in one go:
     "Mỗi lần thêm tối đa 10 ảnh và 200 MB; hãy chia thành nhiều lần."
7. **Máy chưa thiết lập.** With no sync folder chosen: "Chưa chọn thư mục đồng bộ:
   mở trang Đồng bộ để chọn."; the chosen folder gone or unreadable: "Không đọc hoặc ghi được
   thư mục đồng bộ."; sync not turned on: "Máy này chưa bật đồng bộ: bấm “Bật đồng bộ” ở
   trang Đồng bộ." (the sync messages), for adding and for viewing.
8. **Ảnh chưa về.** On the other machine, an image whose file Drive has not downloaded
   yet shows "Ảnh chưa tải về máy này. Hãy chờ Google Drive tải xong." in place of the
   picture; it appears by itself once Drive has it.
9. **Hai máy cùng thêm ảnh chính.** Before a sync, the laptop adds the first poster of
   `Phim B` and the desktop adds another first poster (each becomes main), or both add
   the same picture. After the sync each machine has a conflict "trùng với một bản ghi
   ở máy này" for the other's image. The owner, on one machine, unticks Ảnh chính (or
   deletes one copy of the same picture); the held image applies by itself there, the
   change reaches the other machine and closes its conflict (sync rules for a clash;
   Claude, 2026-12-14, review: rare with one owner, so no special sync rule).

### Admin texts and layout
- Section "Ảnh" (app), model "ảnh" (singular and plural).
- Add form, in this order:
  - **Mục**: every live entry as "Tên (Loại)" in Vietnamese name order (the collection's
    list, collections included); help "Ảnh thuộc về mục này và ẩn theo mục.
    Ví dụ: Truyện A (Truyện)."
  - **Tệp ảnh** (several files at once): help "JPG, PNG, WebP hoặc GIF, tối đa 30 MB mỗi
    ảnh, 10 ảnh mỗi lần. Ảnh đầu tiên của một mục thành ảnh chính."
- Edit form: the small picture, Mục, Kích thước and Ngày thêm read-only; **Ảnh chính**
  (help "Mỗi mục có một ảnh chính, ví dụ poster hoặc ảnh đại diện."). The file and the entry cannot change: delete and add
  again.
- List columns: Ảnh (small picture) · Mục · Ảnh chính · Kích thước · Ngày thêm
  (dd/mm/yyyy HH:MM, Vietnam time). Filters: loại mục (the entry's kind label), ảnh
  chính. Order: newest first. Empty: Django's "0 ảnh" with the Thêm button.
- Adding an image does not change the entry's Cập nhật (an image row leaves its entry
  alone, as a collection item does).

## Rules
- **Types**: JPEG, PNG, WebP, GIF, judged from the content, never from the file name or
  the browser's type. SVG, HEIC and the rest are refused (HEIC: convert to JPG first;
  owner, 2026-12-14). The app therefore never serves a picture that can run script.
  A JPEG carrying extra frames (MPO, written by some cameras and phones) is a JPEG
  (Claude, 2026-12-14, review).
- **Limits** (owner, 2026-12-14): 30 MB per file; 64 megapixels (64 000 000 pixels);
  one upload at most 10 files and 200 MB (1 MB = 1 048 576 bytes). More than 200 MB in
  one request gets the "tối đa 10 ảnh và 200 MB" message before any file is read; the
  admin form shows it before sending (the browser adds up the chosen files), because
  the web server itself refuses a request above about 201 MB with its own page, so it
  never spills an upload to a temporary file (Claude, 2026-12-14, review).
- **Main image**: at most one per entry. The first image added to an entry without a
  main one becomes main. Ticking Ảnh chính unsets the entry's
  other main image; unticking leaves the entry without one.
- **Order** of an entry's images: the main one first, then oldest first.
- **A picture is hidden with its entry** and has no mark of its own ([privacy.md](../privacy.md)). A page made with the PIN takes pictures
  from `/api/nsfw/media/…`, the others from `/api/media/…` (`vault.admin_kit.api_address`).
- **Duplicates**: the same picture (same bytes) once per entry; another entry may have it.
  A second one gives "Ảnh này đã có trong mục.".

## Storage and encryption (Claude, 2026-12-14)
- Folder `PV-Media/` beside `PV-Sync/` and `PV-Backup/` in the sync folder, one subfolder
  per month of upload (UTC): `PV-Media/2026-12/<image id>.age` (the original, unchanged)
  and `PV-Media/2026-12/<image id>.small.age` (the small picture: longest side 480 px,
  WebP quality 80, turned upright from the photo's orientation, first frame of a GIF).
  The path is computed from the id and the upload month, never stored or received, so
  no record can point outside the folder; file names carry ids only.
- **Every image is encrypted**, PUBLIC ones too (owner, 2026-12-14): hiding an entry
  hides its images at once with no file to move, and Explorer and Drive web never show
  a picture. Consequence: losing the sync key loses the images as well as the backups.
- Both files are sealed with the sync key itself ([sync.md](sync.md) → The key (S5a)), as bundles and backups are, and open with any sync key this machine or the
  folder has. No key of their own (owner, 2026-12-25; until then each machine had one, made when a sync key took about 2 s to open a file). So there is
  no second kind of key to keep, back up or lose. Adding a picture follows the same check of the keys as sending a bundle (sync.md → What a bundle holds).
  With more than one key, a new machine opens a picture once the key file it was sealed with has come from Drive too; until then it answers "Không mở được ảnh…".
- Files are written whole under a temporary name, then renamed (the sync folder rule).
  The app never rewrites a media file, and deletes one only for an image deleted for good (→ Deleted for good).
  An upload that fails after writing its files leaves sealed files no row uses (cleaning those up is Deferred).
- Media files are not in the daily backups (size, brief: < 20 GB); the app never
  changes them, and Drive keeps files deleted from the folder in its trash (inference:
  Drive for desktop behaviour, 30 days).
- Uploads are held in memory, never in a temporary file (Windows tools could show a
  PRIVATE picture from `%TEMP%`); decrypted pictures are never written to disk.

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Media` (ảnh) | — (one end: an entry) | `entry` (FK `vault.Entry`, CASCADE, "mục"), `is_primary` ("ảnh chính"), `caption` ("chú thích", ≤ 300, may be empty), `content_type` ("định dạng", choices JPG `image/jpeg`, PNG `image/png`, WebP `image/webp`, GIF `image/gif`), `size` (bytes, "dung lượng"), `width` ("chiều rộng", px), `height` ("chiều cao", px), `sha256` (hex, 64), `created_at` ("ngày thêm"), `deleted_at` ("lúc bỏ vào thùng rác", null = live), `rev` | Unique (entry, sha256) "Ảnh này đã có trong mục."; one `is_primary` per entry (partial unique, "Mục này đã có ảnh chính."); one in the trash is never the main one ("Ảnh trong Thùng rác không thể là ảnh chính."); ordered main first, then `created_at`, then id |

- A record with its own `rev`; it leaves its entry unstamped; read through
  `vault.visible_links(ends=("entry",))`. Purging the entry
  removes its rows (the purge's tombstone does the same on the other machine).
- `__str__` returns the id.

## Use cases (services)
- `add_media(entry_id, *, mode, files, now) -> list[Media]`: the entry resolves
  by mode (hidden, trashed, missing → 404); then every file is checked (the Rules, in this order:
  size, type, pixels, opens fully, duplicate; the first failing file is reported), then
  the sealed files are written, then the rows in one transaction; errors carry the
  file's name and the message.
- `set_primary(media_id, *, mode, primary)`: the Rules; same value → no write.
- `trash_media(media_id, *, mode, now)`, `restore_media(media_id, *, mode)`, `purge_media(media_id, *, mode)`: → In the trash; only the last removes the row (a tombstone for sync).
- `read_picture(media_id, *, mode, small) -> Picture` (bytes and content type): through
  `get_media`; `MediaFileMissing` ("Ảnh chưa tải về máy này. Hãy chờ Google Drive tải
  xong.") when the file is not on this machine yet; `MediaCannotOpen`
  ("Không mở được ảnh: tệp bị hỏng hoặc thiếu chìa khóa đã khóa ảnh. Google Drive đang
  tải thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ.") for a missing key
  or a damaged file. The admin list shows these texts (or the not-set-up message) in
  place of the small picture.

## Reads (selectors)
- `list_media(entry_id, *, mode)`: the entry's visible images in order; a hidden or
  trashed entry → 404.
- `get_media(media_id, *, mode)`: a hidden or trashed
  entry, or a missing id → not found (the same 404 as a random id).
- `media_rows(*, mode)`: every visible image, newest first (the admin list).

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/media?entry={id}` | The entry's visible images (answers whole): `{id, is_primary, caption, content_type, size, width, height, created_at}` |
| POST | `/api/media` | Multipart: `entry`, `files` (1–10), `caption` (for all of them) → the new images |
| PATCH | `/api/media/{id}` | Change `is_primary`, `caption` |
| DELETE | `/api/media/{id}` | Remove (204) |
| GET | `/api/media/{id}/file` | The original picture |
| GET | `/api/media/{id}/small` | The small picture |

Picture responses: the stored content type (`image/webp` for the small one),
`X-Content-Type-Options: nosniff`, `Content-Disposition: inline;
filename="<id>.<ext>"`, `Cache-Control: no-store`. Errors map to 400 with the message
(`{detail, file}` for a file's error, `file` = the uploaded file's name);
`MediaFileMissing` → 404 with its message (the image is visible, so it tells nothing
hidden); not set up → 400 with the sync message.

## Privacy notes
- A caption is shown only with its picture, so it is hidden with it; it is in no search, dedup, export or RAG, and in no address. No
  image counts anywhere in this slice.
- The box "Mục" of the add page says "NSFW" at such an entry, as every box that offers entries does with the PIN: two entries can have the same name and kind.
- Every picture byte goes through `get_media` (the small one through `get_small_media`, which also finds one in the trash); never a static file or a file URL. It is asked again once the bytes were read, or failed
  to be: an NSFW mark that a sync brings while Google Drive is slow gives the 404 of a hidden picture.
- An uploaded file's name is never stored or logged; only a file error echoes it, to
  the same request.
- Known limit (Claude, 2026-12-14): the original is checked against its `sha256` when
  opened; the small picture is not. Someone who can write to the Drive folder could put
  one sealed small picture in place of another. That is
  outside the threat model (`docs/privacy.md`: privacy is a display mode against someone
  looking at the screen), so it is accepted. Such a small picture, once kept on a machine, stays there also
  after the file on Drive is put right.
- Canary: a normal entry with an image, an NSFW entry with
  an image, a trashed entry with an image; the originals carry `CANARY-PRIVATE` in a PNG
  text chunk; probes for every endpoint (writes included); PUBLIC answers for hidden ids
  equal a random id's 404; positive control in PRIVATE mode (the original shows the
  marker; the small picture answers 200).

## Tests (written first)
Rules (each type accepted; PDF, SVG, HEIC, renamed text refused; 30 MB, 64 MP, 10 files,
200 MB limits; truncated file; duplicate on the entry and within one upload; nothing
written when one file fails); main-image rules (first becomes main,
one per entry, unticking, same value no write);
visibility (entry hidden, trashed, restored, purged) with a test over every
combination of NSFW × trashed × mode; storage (paths from id
and month, two sealed files and nothing else, open round trip, an older key opens, missing file →
`MediaFileMissing`, missing key → `MediaCannotOpen` until its key file comes); the small
picture (size, upright, GIF first frame, WebP); no temporary upload file; admin
walk-throughs 1–3 and 6–8 through the services; HTTP headers; canary; sync table, outbox
and owner-text checks.

## Pictures kept on each machine (S6b of `docs/plans/sync-safety.md`)

Approved by the owner (2026-12-22): both machines keep every picture. Where this section differs from the ones above, it wins.

### What the owner gets
Nothing to press or remember. A picture still opens when
Google Drive is not running, and with no internet. The sync page (admin → Đồng bộ → Máy này) has one line that
says so (these texts with the PIN; without it the ones under Privacy):
1. **Everything is here.** "Ảnh: 120 ảnh, đã giữ đủ trên máy này."
2. **Second machine, first day.** "Ảnh: 120 ảnh, 95 ảnh chưa có trên máy này. App tự tải dần khi đang mở; cần
   Google Drive đang chạy và có mạng." An hour later the number is smaller; the owner did nothing.
3. **Disk almost full.** "Ảnh: 120 ảnh, 40 ảnh chưa có trên máy này. Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải:
   dọn bớt ổ đĩa, app sẽ tự tải tiếp." Uploading and viewing go on as usual.
4. No image at all: "Ảnh: chưa có ảnh nào." Sync not turned on yet: no line.

### Why the app keeps the pictures itself
The approved design only counted the pictures that exist online alone and told the owner how to keep
them. That cannot be built on Google Drive:
- Windows marks online-only files with file attributes, and backup tools (Duplicati, Arq) skip files by
  them. Google Drive for desktop sets none: 12 files not in its local cache all looked like ordinary
  local files, full allocated size included (verified on the desktop, 2026-12-22, version 134).
- Rejected: reading Drive's own database (undocumented, changes between versions); asking the owner to
  click "Available offline" (one more thing to remember, and the app could not check it).
- Chosen: each machine keeps its own copy of the sealed files in the data dir. The count is then exact,
  and a picture has three homes: two machines and Drive.
- Cost: disk space on each machine, as much as the pictures take (brief: < 20 GB, estimate).

### How they are kept
- Place: `<data dir>/media/<YYYY-MM>/`, the same names and the same sealed bytes as in `PV-Media`. No
  decrypted picture is ever written to disk. Development and tests use their own data dir.
- **Kept when**:
  - an image is added: written to Drive as today, then here. If only the copy here fails, the image is
    added all the same and the copy is made later;
  - a picture is opened that is not here: read from Drive, shown, kept (in PUBLIC mode too: the copy is
    sealed). If keeping it fails, it is shown all the same;
  - in the background, after each automatic sync and its backup check (at start and every 15 minutes), also
    when that sync failed: newest image first, its small picture before its original, no new file started
    after 5 minutes. The next automatic sync waits for the run, so it comes up to 5 minutes later. A file that cannot be read is skipped until the next run. A file that does not open here is
    tried again at the next run: a missing sync key is already told on the sync page.
- **Checked first**: a file read from Drive is kept only if it opens, and an original only if it matches its
  `sha256`. A copy here that no longer opens, or does not match, is replaced by a good one from Drive when
  the picture is opened.
- **Opening** a picture looks here first, with this machine's own sync keys, and then touches nothing in the
  sync folder. When that does not
  give the picture, it is read from Drive as before, and the answer is Drive's. So a kept picture opens with the folder gone or Drive closed; adding still needs the folder. Sync
  must still be turned on for both, which is asked first.
- **Room**: nothing is kept while the disk of the data dir has less than 5 GB plus 31 MB (one largest picture,
  sealed) free, so keeping never leaves less than 5 GB for the database. One rule for every way of keeping and
  for the page's "tạm ngừng tải" (GB = 1024³ bytes).
- **The folder stays free**: the background run only reads the sync folder and never holds it, so it never
  makes "Đổi thư mục" refuse. Each file is read from the folder chosen at that moment, and the check
  above refuses a wrong one. (Claude, 2026-12-22, plan: holding it file by file would have refused nearly
  every click for the 5 minutes.)
- **Counted**: every image row of this machine, those of trashed entries included. An image is here when
  both its files are.
- A copy goes only when its image is deleted for good (→ Deleted for good).
- The owner guide loses its "Available offline" advice: it would only store everything twice.

### Code
`sync` may not import `media` (media already imports sync), so `media` registers what it does
after an automatic sync and for the page (Pattern: Registry,
as `vault.index_hooks`). One that fails is logged by its error type and stops nothing: the page opens without
its lines.

### Privacy
- The numbers count NSFW images too, so without the PIN there are none: "Ảnh: đã giữ đủ trên máy này." / "Ảnh: còn ảnh chưa có trên
  máy này. App tự tải dần khi đang mở; cần Google Drive đang chạy và có mạng." (or the low-disk sentence).
- When the PIN ends while a picture is opened, neither it nor an error about it is sent
  ([privacy.md](../privacy.md) → Mode of a request, "Asked again").
- Every picture still goes through `get_media` first; where its bytes come from changes no answer for a
  hidden id (the same 404).
- Names here carry ids only; logs carry ids and error types, never a path or a key.

### Tests (written first)
- Round trip: add an image, back up, restore into an empty data dir with only the key files: the image opens.
- Pictures: kept on upload, on opening and in the background; upload succeeds when the copy fails; newest
  first; the 5 minutes; the room (just under, just over); an unreadable file skipped;
  a wrong `sha256` not kept; a damaged copy replaced; opened with the folder gone; changing
  folder during a run; same sealed bytes.
- Page: each text above with its numbers, trashed entries counted; no number in PUBLIC mode; canary.

### Limits and deferred
- A picture whose file on Drive is damaged or gone, with no copy here, stays in the number not here yet; the
  Ảnh list shows which one and why.
- A picture lost or damaged in one home is written back from the other by "Kiểm tra ảnh" ([small-gaps.md](small-gaps.md) → 4). Its limits: a file on Drive that opens but holds another
  picture (moved by hand) is never replaced; a temporary file of an app killed while writing may stay in `PV-Media`; a file another program holds during the check counts as not good until the next "Kiểm tra kỹ".
- Deferred: a copy on a second disk (owner: later); clearing files no row uses.

## In the trash (owner, 2026-12-29)
Deleting a picture moves it to the trash; only deleting it there is for good.
1. On a picture's page or in the list: Xóa → "Đã bỏ ảnh vào Thùng rác." It is gone from Ảnh, from its entry's page and from every answer; its files stay.
2. Thùng rác ([vault.md](vault.md) → The page "Thùng rác") lists it: the small picture, "Ảnh của Phở Gió (Địa điểm)", Loại "Ảnh", Xóa lúc. "Khôi phục" and "Xóa hẳn" as for an entry; "Dọn thùng rác" takes pictures too.
- `Media.deleted_at` ("lúc bỏ vào thùng rác", null = live); travels in the sync as any field. Every read of pictures leaves the trashed ones out; the small picture alone also answers for one in the trash, by the same mode rule.
- A trashed picture is never the main one (database check). Trashing the main one leaves the entry without one, as deleting did; restoring makes it the main one only when the entry has none.
- Adding the same picture again while it is in the trash: "Ảnh này đang ở trong Thùng rác. Khôi phục nó thay vì thêm lại."
- **Its entry goes first**: the pictures of a trashed entry are not listed on their own; they come back or go for good with the entry. One trashed by itself before stays in the trash when its entry comes back.
- The pages that ask: one "Bỏ ảnh này vào Thùng rác?", several "Bỏ những ảnh này vào Thùng rác?".
- API: `DELETE /api/media/{id}` moves to the trash (204); `GET /api/media/trash` (paged, newest first); `POST /api/media/trash/{id}/restore`; `DELETE /api/media/trash/{id}` for good. `POST /api/trash/empty` empties both. A hidden, live or missing id: the same 404.
- NSFW: a picture in the trash is as hidden as its entry.

## Deleted for good (owner, 2026-12-29)
Deleting **in the trash** also deletes the picture files on Google Drive and on both machines. Until then every file stays where it is.

### What the owner gets
1. **A story deleted in the trash.** "Truyện A" with two pictures: when the other machine next syncs and carries the delete out, it removes the four files of the two pictures from `PV-Media`
   and its own copies. This machine's copies go 30 days after the delete was sent. All by itself.
2. **One picture**, trashed on its own and then deleted in the trash: the same, for that picture.
3. **Moved to the trash only**, a picture or an entry: every file stays, on Drive too, so restoring brings the pictures back.
4. **Google Drive closed at that moment**: the files go once it runs again.
5. **The other machine never syncs**, or there is none: the files on Drive go after those 30 days.

The questions of the trash page say it. For an entry: "… Mọi thứ thuộc về nó cũng mất, ảnh thì mất cả trên Google Drive và hai máy, không lấy lại được." For a picture: "Xóa hẳn ảnh này? Ảnh mất cả trên Google Drive và hai máy, không lấy lại được." For all: "Xóa hẳn cả 12 mục đang hiện trong Thùng rác (mọi trang)? Ảnh mất cả trên Google Drive và hai máy, không lấy lại được."

### Rules
- **Only a file whose image was deleted on purpose**: its id stands in a **final** delete (the record itself, or what a delete took with it), and no row has that id now.
  A file that merely has no row is never touched: it may be a picture just added on the other machine whose record has not come yet, or one missing from a restored backup.
- **Final** means that nothing can bring the picture back any more:
  - a delete of the other machine that this machine carried out: at once, as both agree;
  - a delete made here: 30 days after its bundle reached `PV-Sync`. Until then the other machine may still answer "keep it", or have no copy of its own. One not sent, or whose bundle still waits here, is never final: a restored backup would undo it.
    The newest one counts: a picture that came back and was deleted again, a delete confirmed in a conflict and a bundle sent again all start the 30 days anew, also for what an earlier delete of the same record took.
    It also waits while this machine has a sync problem or a received bundle not carried out: the other machine's answer may be in there.
    A machine's own delete stays its own when its bundles are replayed after a restore.
  - not while a conflict about the picture, or about the record whose delete took it, is open, nor while that record is here again.
- Done in the background after each automatic sync, before pictures are fetched; both machines may do it, and a file already gone is fine.
  Drive's two files first, this machine's copies last: a run that stops in between is taken up by the next one.
- Only `<YYYY-MM>/<id>.age` and `<id>.small.age` in `PV-Media` and `<data dir>/media`. Nothing else in the folders, no folder, ever.
- Like fetching, it never holds the sync folder: it uses the folder chosen at that moment, and the names there are looked at again at every run, so a file copied meanwhile by "Đổi thư mục" goes too. The folder gone, or sync not on: nothing is deleted.
- A failure is logged by id and error type, stops nothing else and is tried again at the next run.
- **Kept on the other machine**: when the laptop had edited the story and the owner chooses to keep it there, every file is still there: the laptop never carried the delete out, and the desktop waits its 30 days.

### Limits
- Google Drive keeps deleted files in its own trash for about 30 days (inference, not tested); emptying that trash is the owner's to do.
- A choice "keep it" made more than 30 days after the delete was sent, or whose bundle Google Drive has not shown this machine by then, finds only the copies that machine has; "Kiểm tra ảnh" puts them back on Drive ([small-gaps.md](small-gaps.md) → Pictures). The same for a backup older than the delete, restored without its later bundles.
- Old backups (14 days and 12 months) still hold the text of a deleted entry, sealed, never its pictures.

## Deferred
Images on each entry's own page and poster cards (UI, Phase 9); a collection cover chosen
among its items' posters; cleaning unused files in `PV-Media`; HEIC.

Decisions (owner, 2026-12-14): every image encrypted; the
Pillow library; a separate Ảnh page in admin; JPG, PNG, WebP, GIF up to 30 MB, no HEIC.
