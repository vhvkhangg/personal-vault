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
  looking at the screen), so it is accepted.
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

## Deferred
Images on each entry's own page and poster cards (UI, Phase 9); a collection cover chosen
among its items' posters; captions; cleaning unused files in `PV-Media`; HEIC.

Decisions (owner, 2026-12-14): every image encrypted; a per-image Riêng tư mark; the
Pillow library; a separate Ảnh page in admin; JPG, PNG, WebP, GIF up to 30 MB, no HEIC.
