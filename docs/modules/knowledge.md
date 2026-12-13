# Knowledge (`knowledge`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 7 slice 1
([roadmap.md](../roadmap.md) → Phase 7). Built on the vault core: names, tags, trash,
search, dedup ([vault.md](vault.md)).

## Purpose
The owner's notes (Ghi chú): a title and a markdown body, grouped by tags, found again by
search. Quick ideas, how-tos, things learned. Diary entries are `journal` (Phase 10), the
Obsidian vault is the Reader (Phase 8); a note here lives in the app's database and syncs
like every entry.

## Default sensitivity
PUBLIC (brief §6.1). NSFW → PRIVATE; a per-record override as for every entry, PUBLIC or
PRIVATE (no pin rule: any note may be pinned PUBLIC).

## How the owner uses it (admin)
1. **Thêm ghi chú.** Ghi chú → Thêm. Tiêu đề `Cách pha cà phê phin`; Nội dung
   ```
   ## Dụng cụ
   - Phin nhôm
   - 20 g cà phê
   ```
   tick the tag `Ẩm Thực` under "Chủ đề" (added before at Dữ liệu chung → Tag; the
   vault capitalises each word of a tag name). Lưu → the list shows it on top: Tiêu đề
   "Cách pha cà phê phin", Trích đoạn "## Dụng cụ - Phin nhôm - 20 g cà phê", Tag
   "Ẩm Thực", ★ empty, Cập nhật "13/12/2026 14:05".
2. **Sửa, đổi tên, tìm lại.** Days later the owner opens it, adds the line
   `- Nước 92 °C`, changes the title to `Pha cà phê phin`, ticks Yêu thích, saves: it
   is back on top with ★. The vault search with `nước 92` (module Ghi chú) finds it by
   its body, `pha cà phê phin` by its title; the old title no longer finds it.
3. **Trùng tiêu đề.** Adding a second note titled `pha cà phê phin`: the dedup check
   (`POST /api/dedup`, kind `knowledge.note`) answers "đã có"; saving still works, two
   notes may share a title (dedup warns, never blocks, as for stories).
4. **Hai tag trong nhóm chỉ chọn một.** Ticking both `HE` and `BE` (group "Kết thúc",
   single choice) and saving shows, under the tag field: "Nhóm tag chỉ chọn một (như
   Kết thúc) chỉ nhận một tag cho mỗi mục." Nothing is saved; the owner unticks one.
5. **Ghi chú riêng tư.** A note marked NSFW or Riêng tư (override PRIVATE) is saved only
   in PRIVATE mode; in PUBLIC mode it is absent from every list, search, dedup answer,
   count and export, and its address answers 404.

### Admin texts and layout
Vietnamese, one message per rule, the same text in the API.
- Section "Ghi chú" (app), model "ghi chú" (singular and plural).
- Form, in this order, on add and on edit:
  - **Tiêu đề** (the primary name, prefilled when editing): help "Ví dụ: Cách pha cà
    phê phin. Hai ghi chú trùng tiêu đề vẫn lưu được." Empty or invalid → the vault's
    name message (`InvalidName`).
  - **Nội dung** (a large text box, 20 lines): help "Viết bằng markdown, ví dụ: ## Tiêu
    đề nhỏ, - gạch đầu dòng, **chữ đậm**. Để trống được. Admin hiện nguyên văn; bản
    trình bày đẹp có ở giao diện sau." Too long → "Nội dung dài quá 200 000 ký tự. Hãy
    tách thành nhiều ghi chú."
  - **Tag**: check boxes grouped under each tag group name, groups and tags in their
    usual order; only tags this mode sees. Help "Thêm tag mới ở Dữ liệu chung → Tag.
    Nhóm chỉ chọn một (như Kết thúc) nhận một tag." Two tags of a single-choice group →
    the message in walk-through 4.
  - **Yêu thích** (check box).
  - NSFW and the sensitivity override, as in every entry admin.
- List columns: Tiêu đề · Trích đoạn (the first 80 characters of the body on one line,
  "…" when cut; empty body → "—") · Tag (comma-separated) · ★ (Yêu thích) · Cập nhật
  (dd/mm/yyyy HH:MM, Vietnam time). Filters: "tag" (one tag, listed as "Chủ đề · Ẩm
  Thực", only tags this mode sees; a shared kit filter) and "yêu thích" (Có / Không).
  Order: most recently updated first, then newest created. Empty list: Django's usual
  "0 ghi chú" with the Thêm button.
- No rating in the note admin or export (owner, 2026-12-13): ★ Yêu thích marks the notes
  that matter. The shared vault rating endpoint still accepts any entry, and the API
  detail carries the shared entry fields (`rating` included, null unless set there).
- Deleting moves the note to the trash (Dữ liệu chung → Thùng rác), as for every entry.

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Note` (ghi chú) | `Entry` | `body` (text "nội dung", markdown, may be empty, ≤ 200 000 characters) | Title = the primary name; aliases, tags, favourite, trash from the vault |

- The title is the entry's primary name (Vietnamese), so search, dedup and export work
  as for every entry. A note needs a title (owner, 2026-12-13).
- `body` is stored NFC with LF line ends (a Windows text box sends CRLF), blank space at
  the start and end trimmed; nothing else changes. The limit keeps sync bundles and the
  search index small (a long chapter is about 50 000 characters).
- Seed (owner, 2026-12-13): a tag group "Chủ đề" (multiple choice, no tags) after the
  existing groups, added by an insert-only vault data migration with a fixed id and
  `SEED_REV`, like the vault tag seed; its reverse removes it only while it has no tags.
  Tags stay shared by every kind ([vault.md](vault.md) → Slice 5).

## Use cases (services)
`knowledge`:
- `create_note(*, mode, now, names, body, nsfw, sensitivity_override)`: at least one
  name, the first primary; the body rules above (`InvalidNoteBody`); through
  `vault.create_entry`, then `ensure_still_visible` and `add_names`, as `create_person`.
  In PUBLIC mode a note that would be PRIVATE is refused
  (`PrivateRecordNeedsPrivateMode`), as is a PUBLIC pin (`refuse_public_pin`).
- `update_note(entry_id, *, mode, now, changes)`: only the key `body` (any other key →
  `InvalidNoteBody`); the same rules; a hidden, trashed or missing id is "not found"; an
  empty change, or the same body, writes nothing; through `vault.save_with_stamp`.

`vault` (new, shared by every module's admin; listed in [vault.md](vault.md) when the
slice closes):
- `rename_entry(entry_id, *, mode, now, text)`: the entry's primary name becomes
  `text` (the name rules of `add_name`). Same normalised form as the current primary →
  only its text changes (`cà phê` → `Cà phê`). Same as another name of the entry → that
  name becomes primary with this text, and the old primary is removed. Otherwise a new
  primary name (the old primary's language) replaces the old one. One stamp; the same
  mode rules as `add_name`; nothing written when the text is unchanged.
- `set_entry_tags(entry_id, tag_ids, *, mode, now)`: the entry ends with exactly these
  of the tags this mode sees; tags it cannot see stay as they are. Every id through
  `get_tag` (hidden or unknown → not found); two tags of one single-choice group →
  `OneTagPerGroup` (message in walk-through 4), checked before any write by
  `check_tag_choice(tag_ids, *, mode)`, which the admin form also calls. One stamp when
  something changed, none otherwise; the same mode rules as `tag_entry` / `untag_entry`.
- Names, tags, favourite, sensitivity and the trash keep their existing vault endpoints
  and services.

Admin (shared kit, `vault.admin_kit`): the title field on edit too, the grouped tag
field, the tag list filter and the Yêu thích box, saved through `rename_entry`, `set_entry_tags` and
`set_favorite`; the note admin is the first user, the other entry admins may adopt them
later.

## Reads (selectors)
- `list_notes(*, mode, tag_ids, favorite)`: most recently updated first, then newest
  created; through `entry_rows` (the vault tag filter rule).
- `get_note(entry_id, *, mode)`: hidden, trashed and missing look alike (404).
- Search: module search `module="knowledge"`; the search source adds the body. Dedup
  kind `knowledge.note`.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/notes` | List (query `tags`, `favorite`), paged like the other lists |
| POST | `/api/notes` | Create `{names, body, nsfw, sensitivity_override}` |
| GET | `/api/notes/{id}` | Detail: the entry fields and `body` (raw markdown; names and tags via `/api/entries/{id}/…`) |
| PATCH | `/api/notes/{id}` | Change `{body}` |

The API returns the body as written; whoever renders it (the UI, Phase 9) sanitises it
with nh3 (brief §12). Nothing renders markdown in this slice; the admin shows the text in
a text box, which escapes it.

## Export
`notes.md`, title "Ghi chú": Tiêu đề · Tên khác · Tag · Yêu thích · Cập nhật
(dd/mm/yyyy) · Nội dung (the whole body on one line, by the renderer's rule: line breaks
become spaces). Sorted by title in Vietnamese order, as every export.

## Privacy notes
- Reads through `entry_rows` / `get_entry`; the body is the note's own text and follows
  its sensitivity (search document, export row, canary), never another entry's.
- `set_entry_tags` never removes or reveals a tag the mode cannot see; `rename_entry`
  resolves the entry through `get_entry` (hidden → not found).
- Canary: PRIVATE notes (NSFW, override) with `CANARY-PRIVATE` in title and body; probes
  for every endpoint above, writes included; the export and module search too.
- No link to other entries in this slice, so no link rule applies.

## Tests (written first)
Body rules (NFC, CRLF → LF, trim, empty allowed, the limit and its message); create and
update (only `body`, empty or same change writes nothing, PUBLIC-mode refusal of a
PRIVATE note and of a PUBLIC pin, hidden/trashed → 404); order (updated, then created);
tag and favourite filters with a hypothesis property (PUBLIC list equals the list
without hidden entries); search by body and by title, not by an old title after a
rename; dedup kind; `rename_entry` (three cases, unchanged text writes nothing, hidden →
404); `set_entry_tags` (add, remove, unchanged writes nothing, single-choice refusal
before any write, a hidden tag kept); export columns and one-line body, no rating;
admin walk-throughs 1–4 through the services (excerpt, ★, date format, no rating field,
the tag message, the tag filter offering only visible tags); the "Chủ đề" seed (fixed id, `SEED_REV`, insert-only, reverse);
canary over every endpoint; `SYNC_TABLE` and the owner-text checks cover the new model.

## Deferred
- Rendering markdown (Reader parser, Phase 8; UI, Phase 9); links between notes
  (`[[…]]`) and backlinks (Phase 8); images in notes (`media`, slice 3); notes in
  collections (slice 2); notes as a RAG source (Phase 8); importing notes from `.md`
  (import 2).
- The title, tag and Yêu thích fields and the tag filter in the other entry admins (stories, films,
  people, accounts, wallets): when the owner asks; the kit pieces are ready.

Decisions (owner, 2026-12-13): the Phase 7 order in the roadmap; a title is required;
the admin shows raw markdown until the UI; no rating on notes, ★ Yêu thích instead; seed
the tag group "Chủ đề". Claude (2026-12-13): title, tags and Yêu thích editable in the
note admin through two new vault services, since a tagged note module the owner cannot
tag in admin would be a dead end.
