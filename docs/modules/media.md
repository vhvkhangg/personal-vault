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

## Default sensitivity
An image follows its entry (brief §6.1): it is visible exactly when its entry is visible
and live (an entry in the trash hides its images). An image may also be marked **Riêng
tư** (owner, 2026-12-14): then it is PRIVATE even when its entry is PUBLIC (the most
restrictive wins). Every image belongs to an entry; an image row whose entry this machine
does not have (a bundle ahead of its entry) is held by sync and never shown, which keeps
the brief's rule "unattached media is PRIVATE".

## How the owner uses it (admin)
The admin is a PRIVATE-mode tool; walk-throughs 4 and 5 show PUBLIC mode through the API.
Images are added on the separate "Ảnh" page (owner, 2026-12-14); on each entry's own page
with the UI (Phase 9).
1. **Thêm poster.** Ảnh → Thêm. Mục `Truyện A (Truyện)`; Tệp ảnh: `poster.jpg` (2,4 MB);
   Lưu → back on the list with "Đã thêm 1 ảnh."; the row shows the small picture, Mục
   "Truyện A (Truyện)", Ảnh chính ✓, Riêng tư —, Kích thước "1200 × 1800", Ngày thêm
   "14/12/2026 10:05". It was the entry's first image, so it became the main one.
2. **Thêm nhiều ảnh một lần.** Ảnh → Thêm, Mục `Phim B (Phim)`, three files chosen at
   once → "Đã thêm 3 ảnh."; the first one becomes Ảnh chính because the film had none.
3. **Đổi ảnh chính, ẩn, xóa.** The owner opens the second still, ticks Ảnh chính, saves →
   it is the main one and the first is not. On the third, ticks Riêng tư → in PUBLIC mode
   it is gone. Deleting the first (Xóa, then Django's confirm page) removes it from every
   list; the film keeps its other stills.
4. **Ảnh của mục riêng tư.** `Truyện D` is NSFW (PRIVATE). In PUBLIC mode its images are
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
    list, collections included); help "Ảnh thuộc về mục này và theo mức riêng tư của
    nó. Ví dụ: Truyện A (Truyện)."
  - **Tệp ảnh** (several files at once): help "JPG, PNG, WebP hoặc GIF, tối đa 30 MB mỗi
    ảnh, 10 ảnh mỗi lần. Ảnh đầu tiên của một mục thành ảnh chính."
  - **Riêng tư** (off): help "Ẩn ảnh này ở chế độ công khai, kể cả khi mục là công
    khai." Ticked, it applies to every file of this upload.
- Edit form: the small picture, Mục, Kích thước and Ngày thêm read-only; **Ảnh chính**
  (help "Mỗi mục có một ảnh chính, ví dụ poster hoặc ảnh đại diện. Ảnh riêng tư không làm
  ảnh chính được."); **Riêng tư**. The file and the entry cannot change: delete and add
  again.
- List columns: Ảnh (small picture) · Mục · Ảnh chính · Riêng tư · Kích thước · Ngày thêm
  (dd/mm/yyyy HH:MM, Vietnam time). Filters: loại mục (the entry's kind label), ảnh
  chính, riêng tư. Order: newest first. Empty: Django's "0 ảnh" with the Thêm button.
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
  main one becomes main, unless it is Riêng tư. Ticking Ảnh chính unsets the entry's
  other main image; unticking leaves the entry without one. A Riêng tư image cannot be
  main: ticking both → "Ảnh riêng tư không làm ảnh chính được."; ticking Riêng tư on the
  main image makes it not main.
- **Order** of an entry's images: the main one first, then oldest first.
- **PUBLIC mode** (API), as for entries: adding, deleting and setting the main image are
  allowed on a visible image of a visible entry; marking an image Riêng tư is allowed
  (it hides it); adding an image already marked Riêng tư is refused with the vault's
  "Mở khóa chế độ riêng tư (PIN) để thêm hoặc giữ một mục riêng tư." (PUBLIC mode never
  creates a PRIVATE record); a Riêng tư image is not found in PUBLIC mode, so only
  PRIVATE mode can remove the mark.
- **Duplicates**: the same picture (same bytes) once per entry; another entry may have it.
  The check covers every image of the entry, Riêng tư ones too (the database allows one
  copy). When the only match is a Riêng tư image that the mode cannot see (PUBLIC), the
  answer is the vault's fixed dedup message "Đã có trong mục riêng tư" with nothing else,
  as for names (`docs/privacy.md` → Dedup); a visible match gives "Ảnh này đã có trong
  mục." (Claude, 2026-12-14, raised by Codex during the build: the plain message would
  have confirmed a hidden image as a normal one, and asking for the PIN on every upload
  would break adding a poster to a PUBLIC film in PUBLIC mode.)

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
- Encryption uses an age X25519 key per machine, not the sync key itself: a sync key
  (scrypt) open takes about 2 s on the laptop, an X25519 open of a 3 MB picture about
  10 ms (verified 2026-12-14). Each machine's key is the file `PV-Media/keys/<key id>.age`
  (`key id` = the machine's sync `machine_id`), sealed with the sync key, created on the
  machine's first upload; each image row names the key that sealed it. Per-machine keys
  mean two machines never race to create one shared key. A key is opened once per app
  process (about 2 s for the first picture after a start) and kept in memory only; a
  failed open (key missing) is remembered for 60 s, so a list of images tries each
  key at most once a minute. A machine never makes a new key while any image row names
  its key id (after a restore, Drive may not have downloaded `keys/` yet): it answers
  "Ảnh chưa tải về máy này…" instead, so no second key can replace the one those
  images need (Claude, 2026-12-14, review). A key is made only in PRIVATE mode: in PUBLIC
  mode a missing key file always answers the one fixed message "Máy này chưa có khóa ảnh:
  mở khóa chế độ riêng tư (PIN) để thêm ảnh đầu tiên, hoặc chờ Google Drive tải khóa về.",
  so whether hidden images name the key never changes the answer (raised by Codex in
  round 1; the admin is PRIVATE-only, so only the API sees it).
- Files are written whole under a temporary name, then renamed (the sync folder rule).
  The app never rewrites or deletes a media file: deleting an image removes its row only.
  So a restored backup always finds its files, and an upload that fails after writing
  its files leaves sealed files no row uses (cleaning those up is Deferred).
- Media files are not in the daily backups (size, brief: < 20 GB); the app never
  changes them, and Drive keeps files deleted from the folder in its trash (inference:
  Drive for desktop behaviour, 30 days).
- Uploads are held in memory, never in a temporary file (Windows tools could show a
  PRIVATE picture from `%TEMP%`); decrypted pictures are never written to disk.

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Media` (ảnh) | — (one end: an entry) | `entry` (FK `vault.Entry`, CASCADE, "mục"), `is_primary` ("ảnh chính"), `is_private` ("riêng tư"), `key` (UUID "khóa"), `content_type` ("định dạng", choices JPG `image/jpeg`, PNG `image/png`, WebP `image/webp`, GIF `image/gif`), `size` (bytes, "dung lượng"), `width` ("chiều rộng", px), `height` ("chiều cao", px), `sha256` (hex, 64), `created_at` ("ngày thêm"), `rev` | Unique (entry, sha256) "Ảnh này đã có trong mục."; one `is_primary` per entry (partial unique, "Mục này đã có ảnh chính."); check: not both main and private; ordered main first, then `created_at`, then id |

- A record with its own `rev`; it leaves its entry unstamped; read through
  `vault.visible_links(ends=("entry",))` plus the Riêng tư rule. Purging the entry
  removes its rows (the purge's tombstone does the same on the other machine).
- `__str__` returns the id.

## Use cases (services)
- `add_media(entry_id, *, mode, files, private, now) -> list[Media]`: the entry resolves
  by mode (hidden, trashed, missing → 404); in PUBLIC mode a missing key file is answered
  next (Storage and encryption); then every file is checked (the Rules, in this order:
  size, type, pixels, opens fully, duplicate; the first failing file is reported), then
  the sealed files are written, then the rows in one transaction; errors carry the
  file's name and the message.
- `set_primary(media_id, *, mode, primary)`, `set_private(media_id, *, mode, private)`:
  the Rules; same value → no write.
- `delete_media(media_id, *, mode)`: removes the row (a tombstone for sync).
- `read_picture(media_id, *, mode, small) -> Picture` (bytes and content type): through
  `get_media`; `MediaFileMissing` ("Ảnh chưa tải về máy này. Hãy chờ Google Drive tải
  xong.") when the file or the key file is not on this machine yet; `MediaCannotOpen`
  ("Không mở được ảnh: tệp bị hỏng hoặc thiếu chìa khóa đã khóa ảnh. Google Drive đang
  tải thì đợi một lát; nếu vẫn vậy, chép các file PV-Chia-khoa từ máy kia vào thư mục đồng bộ.") for a missing key
  or a damaged file. The admin list shows these texts (or the not-set-up message) in
  place of the small picture.

## Reads (selectors)
- `list_media(entry_id, *, mode)`: the entry's visible images in order; a hidden or
  trashed entry → 404.
- `get_media(media_id, *, mode)`: a Riêng tư image in PUBLIC mode, a hidden or trashed
  entry, or a missing id → not found (the same 404 as a random id).
- `media_rows(*, mode)`: every visible image, newest first (the admin list).

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/media?entry={id}` | The entry's visible images (answers whole): `{id, is_primary, is_private, content_type, size, width, height, created_at}` |
| POST | `/api/media` | Multipart: `entry`, `private` (default false), `files` (1–10) → the new images |
| PATCH | `/api/media/{id}` | Change `is_primary`, `is_private` |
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
- Images carry no names, captions or text: nothing for search, dedup, export or RAG; no
  image counts anywhere in this slice.
- Every picture byte goes through `get_media`; never a static file or a file URL.
- An uploaded file's name is never stored or logged; only a file error echoes it, to
  the same request.
- A Riêng tư mark set on the other machine hides the image here at once, also while its
  change waits in a conflict or its received bundle waits (owner, 2026-12-21;
  [sync.md](sync.md) → Slice 4). It then stops being the main image. Taking the mark off
  while such a bundle waits is refused: "Ảnh này đang chờ lệnh ẩn từ máy kia: đồng bộ xong
  rồi thử lại." In an open conflict the owner may take it off, as for entries. Known limit: a bundle behind a missing one is not read yet (as for entries).
- Known limit (Claude, 2026-12-14): the original is checked against its `sha256` when
  opened; the small picture is not. Someone who can write to the Drive folder could put
  one sealed small picture in place of another sealed by the same machine key. That is
  outside the threat model (`docs/privacy.md`: privacy is a display mode against someone
  looking at the screen), so it is accepted. Such a small picture, once kept on a machine, stays there also
  after the file on Drive is put right.
- Canary: a PUBLIC entry with a public image and a Riêng tư image, a PRIVATE entry with
  an image, a trashed entry with an image; the originals carry `CANARY-PRIVATE` in a PNG
  text chunk; probes for every endpoint (writes included); PUBLIC answers for hidden ids
  equal a random id's 404; positive control in PRIVATE mode (the original shows the
  marker; the small picture answers 200).

## Tests (written first)
Rules (each type accepted; PDF, SVG, HEIC, renamed text refused; 30 MB, 64 MP, 10 files,
200 MB limits; truncated file; duplicate on the entry and within one upload; nothing
written when one file fails); main-image rules (first becomes main, not when private,
one per entry, private not main, unticking, same value no write); PUBLIC-mode rules;
visibility (entry hidden, trashed, restored, purged; Riêng tư) with a test over every
combination of entry sensitivity × trashed × Riêng tư × mode; storage (paths from id
and month, sealed files differ from the original, open round trip, key file created once
per machine and reused, a second machine's key opens its images, missing file and
missing key file → `MediaFileMissing`, missing key → `MediaCannotOpen`); the small
picture (size, upright, GIF first frame, WebP); no temporary upload file; admin
walk-throughs 1–3 and 6–8 through the services; HTTP headers; canary; sync table, outbox
and owner-text checks.

## Keys in the backups, pictures kept on each machine (S6 of `docs/plans/sync-safety.md`, 2026-12-22)

Approved by the owner (2026-12-22): both machines keep every picture. Two slices: **S6a** the image
keys, **S6b** the pictures. Where this section differs from the ones
above, it wins once its slice is built.

### What the owner gets
Nothing to press or remember. A picture still opens when its key file is gone from Google Drive, when
Google Drive is not running, and with no internet. The sync page (admin → Đồng bộ → Máy này, PRIVATE
mode only) has one line that says so:
1. **Everything is here.** "Ảnh: 120 ảnh, đã giữ đủ trên máy này."
2. **Second machine, first day.** "Ảnh: 120 ảnh, 95 ảnh chưa có trên máy này. App tự tải dần khi đang mở; cần
   Google Drive đang chạy và có mạng." An hour later the number is smaller; the owner did nothing.
3. **Disk almost full.** "Ảnh: 120 ảnh, 40 ảnh chưa có trên máy này. Ổ đĩa còn dưới 5 GB nên app tạm ngừng tải:
   dọn bớt ổ đĩa, app sẽ tự tải tiếp." Uploading and viewing go on as usual.
4. **The key file was deleted.** `PV-Media\keys` was emptied by mistake. The pictures still open, and the next
   sync with something to send, or the next backup, puts the file back.
5. **A key not here yet.** A second line: "Chưa sao lưu được chìa khóa của 3 ảnh: Google Drive đang tải hoặc thiếu
   chìa khóa đồng bộ. App tự thử lại ở lần sao lưu tới."
6. No image at all: "Ảnh: chưa có ảnh nào." and no second line. Sync not turned on yet: neither line.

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

### S6a: the image keys
- `MediaKey` keeps the bytes of a key file as they are (sealed with the sync key) in the database. The
  daily backup is a copy of the database, so it holds them with **no change to the backup format**.
- **Kept when**: this machine makes or uses its key (before any picture is sealed with it); and at the start of
  every backup, for each file `PV-Media/keys/<uuid>.age` whose id has no copy yet, so each machine keeps
  the other's key too. A file is kept only if it opens and holds an image key; otherwise it is tried
  again at the next backup. Other names and files above 10 KB are ignored.
- **Put back when**: at the start of a backup, and when this machine needs its own key for an upload in
  PRIVATE mode, a kept key whose file is missing is written again, byte for byte.
- **Never replaced**: neither an existing key file nor a kept copy is ever overwritten, also when they
  differ. To open a picture the app tries the key in the file, then the kept one; the picture fails only
  when both do. A new picture is sealed with the key in the file, or with the kept one when the file does
  not open.
- A new key for this machine is made only when there is no file, no kept copy and no image row naming it.
- Nothing about keys stops or fails a backup: a folder that cannot be listed or written is logged (ids
  only) and the backup goes on.
- PUBLIC mode is unchanged: a missing key file answers the one fixed "Máy này chưa có khóa ảnh…" for an
  upload, kept copy or not, and nothing is put back by that request.

### S6b: the pictures
- Place: `<data dir>/media/<YYYY-MM>/`, the same names and the same sealed bytes as in `PV-Media`. No
  decrypted picture is ever written to disk. Development and tests use their own data dir.
- **Kept when**:
  - an image is added: written to Drive as today, then here. If only the copy here fails, the image is
    added all the same and the copy is made later;
  - a picture is opened that is not here: read from Drive, shown, kept (in PUBLIC mode too: the copy is
    sealed). If keeping it fails, it is shown all the same;
  - in the background, after each automatic sync and its backup check (at start and every 15 minutes), also
    when that sync failed: newest image first, its small picture before its original, no new file started
    after 5 minutes. The next automatic sync waits for the run, so it comes up to 5 minutes later. A file that cannot be read is skipped until the next run. Pictures whose key does not
    open here are not read at all, so a missing key never downloads the same files again and again.
- **Checked first**: a file read from Drive is kept only if it opens, and an original only if it matches its
  `sha256`. A copy here that no longer opens, or does not match, is replaced by a good one from Drive when
  the picture is opened.
- **Opening** a picture looks here first, with the key kept in the database, and then touches nothing in the
  sync folder (the image key itself is opened with this machine's own sync keys first). When that does not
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
- Copies are never deleted, as on Drive: a restored backup finds its pictures. Deleting an image removes
  its row only.
- The owner guide loses its "Available offline" advice: it would only store everything twice.

### Model (not synced)
| Model | Fields | Notes |
|:---|:---|:---|
| `MediaKey` (khóa ảnh) | `key` (UUID, primary key, "khóa"), `sealed` (bytes, "nội dung đã khóa"), `kept_at` ("ngày giữ") | One machine's own copy, so no `rev` and no outbox row; not in admin, API, search, export or RAG |

### Code
`sync` may not import `media` (media already imports sync), so `media` registers what it does before a
backup, after an automatic sync and for the page (Pattern: Registry, as `vault.hide_guards`). One that fails is
logged by its error type and stops nothing: the page opens without its lines.

### Privacy
- Both lines are shown in PRIVATE mode only: they count PRIVATE images. PUBLIC mode has no such number.
- Every picture still goes through `get_media` first; where its bytes come from changes no answer for a
  hidden id (the same 404).
- Names here carry ids only; logs carry ids and error types, never a path or a key.

### Tests (written first)
- Keys: own key kept when made; the other machine's kept at a backup; one that does not open is not kept
  and is tried again; wrong names and big files ignored; a missing file put back with the same bytes; a
  different file or copy never replaced, and pictures of either key open; no new key while a copy exists;
  a folder that fails does not fail the backup; PUBLIC answers the same with and without a kept copy; an
  upload never replaces a different kept key.
- Round trip: add an image, back up, empty `PV-Media/keys` and the key table, restore, open the image.
- Pictures: kept on upload, on opening and in the background; upload succeeds when the copy fails; newest
  first; the 5 minutes; the room (just under, just over); an unreadable file skipped; a key that does not open:
  nothing read; a wrong `sha256` not kept; a damaged copy replaced; opened with the folder gone; changing
  folder during a run; same sealed bytes.
- Page: each text above with its numbers, trashed entries counted, nothing in PUBLIC mode; canary.

### Limits and deferred
- Until S7, restoring an older backup drops keys kept after it. They come back from their files at the
  next backup, and the replaced database is moved aside, not deleted.
- Two different valid keys under one id (one machine's database running on two computers): the file's key seals
  new pictures and only the kept one is in the backups, so losing that file loses those pictures. The app itself
  never makes a second key.
- A picture whose file on Drive is damaged or gone, with no copy here, stays in the number not here yet; the
  Ảnh list shows which one and why.
- Deferred: writing a picture deleted from Drive back from a machine that keeps it (Drive's trash holds it
  for 30 days, inference; for S8, with a sync folder lost for good); a copy on a second disk (owner:
  later); clearing files no row uses.

## Deferred
Images on each entry's own page and poster cards (UI, Phase 9); a collection cover chosen
among its items' posters; captions; cleaning unused files in `PV-Media`; HEIC.

Decisions (owner, 2026-12-14): every image encrypted; a per-image Riêng tư mark; the
Pillow library; a separate Ảnh page in admin; JPG, PNG, WebP, GIF up to 30 MB, no HEIC.
