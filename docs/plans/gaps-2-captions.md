# Plan: captions of pictures, and back to the entry's page

**Goal**: every picture can have a caption; pictures added from a place's page lead back to that page.
Spec, read first: `docs/modules/small-gaps.md` → 4. Pictures (only "Caption" and the sentence below it), API, Texts, Privacy. `media.md` → Rules, API. "Kiểm tra ảnh" is another plan; notes show pictures with plan 6.
Approved: one additive migration, `Media.caption = CharField(max_length=300, default="", blank=True)`, label "chú thích". No new constraint, no dependency; the bundle format version stays.

## Code (`backend/apps/media`)
- `services/pictures.py`
  - One rule for the text: NFC, every run of white space (line breaks too) becomes one space, ends cut, then ≤ 300 characters, else the new error `CaptionTooLong` "Chú thích dài quá 300 ký tự."; not a `str`: the same error class as the modules' other wrong values, with a Vietnamese text. The number stands once.
  - `add_media(…, caption: str = "")`: the caption of every picture of that upload, checked before a file is opened or sealed.
  - `update_media(media_id, *, mode, changes)`: `is_primary` and `caption`, only the keys given; one transaction, one stamp for the picture when both change, no write when nothing changes. The rule of the main picture stays in one place; `set_primary` stays and shares it.
- `api.py`, `schemas.py`: `MediaOut` answers `caption`; `POST /api/media` takes the form field `caption` (""); `PATCH` takes `is_primary` and `caption`, each optional, at least one key as the other PATCHes of the app do; a null is refused. Refusals 400 with the text.
- `admin.py`
  - Edit page: Chú thích, a one-line box, help "Ví dụ: Bàn cạnh cửa sổ. Tối đa 300 ký tự."; the picture's `alt` is its caption.
  - Add page: Chú thích, not required, help "Dùng cho mọi ảnh lần này; sửa từng ảnh sau." A refused upload keeps what was typed.
  - The error stands at the box, not as a 500, on both pages; the box itself does not cut the text silently.
  - List: a column "Chú thích" ("—" when empty, first 60 characters and "…" when longer), and the `alt` of the small picture.
  - After adding: opened with `?entry=<id>` and that entry visible in this mode, live and with an edit page → back to that page, else the list as now. The address is made by `reverse` from the entry's kind (look for the helper the app has), never taken from the request.
- `location/admin.py`: the caption stands under each picture ("" shows nothing) and is its `alt`; the "Thêm ảnh" link stays. Text goes through `format_html`, never `mark_safe`.
- Sync carries the field like every other of the record: look at what the last added column (`Media.deleted_at`, `Place.last_visited_on`) needed in `sync` and in its tests, and do the same. The caption is a choice of its own in a conflict.

## Tests first
- Services: kept as typed in NFC; line breaks and double spaces become one space; 300 pass and 301 refused, counted after the clean-up; an upload of three gets it three times; too long → no file written, no row; `update_media` with one key leaves the other alone, with both writes one outbox row for the picture, with the same values writes none; hidden, trashed or unknown id → not found.
- API: caption in the list, add and patch; `{}` as the other PATCHes answer; null, number, 301 characters → 400 or 422 with nothing written; a patch of an NSFW picture without the PIN is 404 with the same body as an unknown id.
- Admin: both pages save it; the errors; `<script>` in a caption comes out escaped in the list, on the edit page and on the place's page, as text and in `alt`; the list's column; the way back: from a place, from a story, `?entry=` of an NSFW entry without the PIN, of a trashed entry, of an unknown id, `?entry=x` and none → the list, without a word about the hidden one.
- Sync: caption changed on one machine reaches the other; changed on both → a conflict that shows "Chú thích"; one changed the caption and the other made it the main picture → what the rules of `sync.md` give for two fields of one record.
- Canary: `factory.py` gives the NSFW entry's picture a caption with the canary text and the public one a harmless caption; the PATCH probe also sends a caption; the admin's list and edit page are read. `test_outbox_complete.py` lists the new service; `test_owner_text.py` passes.
- Migration: forward and back.

## Checks to run
`backend/apps/media/tests`, `backend/apps/location/tests`, the tests of `sync` that you touch, `backend/tests/test_migrations.py`, `test_outbox_complete.py`, `test_owner_text.py`, `test_architecture.py`; the canary scan with `-k "media or place or admin"`; the light `check.py` steps.

## Done when
The owner can write "Bàn cạnh cửa sổ" for a picture, sees it under the picture on the place's page, and comes back to that page after adding. A behaviour the spec leaves open: stop and report.
