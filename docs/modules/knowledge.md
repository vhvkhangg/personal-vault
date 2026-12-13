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
   tag `Ẩm thực` (in the group "Chủ đề"). Lưu → the list shows it on top: Tiêu đề
   "Cách pha cà phê phin", Trích đoạn "## Dụng cụ - Phin nhôm - 20 g cà phê", Tag
   "Ẩm thực", Cập nhật "13/12/2026 14:05".
2. **Sửa và tìm lại.** Days later the owner opens it, adds `- Nước 92 °C`, saves: it
   moves back to the top (most recently edited first). The vault search with the words
   `nước 92` (module Ghi chú) finds it by its body; `cà phê phin` finds it by its title.
3. **Trùng tiêu đề.** Adding a second note titled `cách pha cà phê phin`: the dedup check
   (`POST /api/dedup`, kind `knowledge.note`) answers "đã có"; saving still works, two
   notes may share a title (dedup warns, never blocks, as for stories).
4. **Ghi chú riêng tư.** A note marked Riêng tư (override PRIVATE) or NSFW is saved only
   in PRIVATE mode; in PUBLIC mode it is absent from every list, search, dedup answer,
   count and export, and its address answers 404.

Admin texts (Vietnamese, one message per rule, the same in the API):
- Model name "Ghi chú" (plural "Ghi chú"); fields Tiêu đề, Nội dung.
- Tiêu đề help text: "Ví dụ: Cách pha cà phê phin. Hai ghi chú trùng tiêu đề vẫn lưu
  được." A missing title uses the vault's message for a missing primary name.
- Nội dung help text: "Viết bằng markdown, ví dụ: ## Tiêu đề nhỏ, - gạch đầu dòng,
  **chữ đậm**. Để trống được. Admin hiện nguyên văn; bản trình bày đẹp có ở giao diện
  sau." [NEEDS CLARIFICATION: raw markdown in admin until the UI, Q3]
- Body too long: "Nội dung dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú."
- A PRIVATE note written in PUBLIC mode: the vault's fixed message
  (`PrivateRecordNeedsPrivateMode`).
- List columns: Tiêu đề · Trích đoạn · Tag · ★ (Yêu thích) · Cập nhật (Vietnam time,
  as the other lists). Filters: Tag, Yêu thích. No rating column or field
  [NEEDS CLARIFICATION: no rating on notes, Q4].
- Empty list: Django's usual "0 Ghi chú" with the Thêm button.

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Note` (Ghi chú) | `Entry` | `body` (text, markdown, may be empty, ≤ 200 000 characters) | Title = the primary name; aliases, tags, favourite, trash from the vault |

- The title is the entry's primary name (language Vietnamese by default), so search,
  dedup and export work as for every entry. At least one name is required
  [NEEDS CLARIFICATION: a title is required, Q2].
- `body` is stored NFC with LF line ends (a Windows textarea sends CRLF), leading and
  trailing blank space trimmed; nothing else changes. The limit keeps sync bundles and
  the search index small (a long chapter is about 50 000 characters).
- Seed [NEEDS CLARIFICATION: Q5]: a tag group "Chủ đề" (multiple choice, no tags), added
  by an insert-only data migration with a fixed id and `SEED_REV`, like the vault tag
  seed; the owner adds tags to it. Tags stay shared by every kind ([vault.md](vault.md)
  → Slice 5).

## Use cases (services)
- `create_note(*, mode, now, names, body, nsfw, sensitivity_override)`: at least one
  name, the first primary (`vault.add_names`); the body rules above
  (`InvalidNoteBody`); through `vault.create_entry`. In PUBLIC mode a note that would be
  PRIVATE is refused (`PrivateRecordNeedsPrivateMode`).
- `update_note(entry_id, *, mode, now, changes)`: only the key `body`; the same rules; a
  hidden, trashed or missing id is "not found"; an empty change, or the same body,
  writes nothing; through `vault.save_with_stamp`.
- Names, tags, favourite, sensitivity and the trash: the vault endpoints and services.
- Admin: add (title, body, NSFW / Riêng tư), edit, delete (moves the note to the
  trash); it lists live notes only; writes through the services with the shared admin
  kit.

## Reads (selectors)
- `list_notes(*, mode, tag_ids, favorite)`: most recently updated first, then newest
  created; through `entry_rows` (the vault tag filter rule); the API pages it as the
  other lists.
- `get_note(entry_id, *, mode)`: hidden, trashed and missing look alike (404).
- Search: module search `module="knowledge"`; the search source adds the body. Dedup
  kind `knowledge.note`.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/notes` | List (query `tags`, `favorite`), paged |
| POST | `/api/notes` | Create `{names, body, nsfw, sensitivity_override}` |
| GET | `/api/notes/{id}` | Detail: the entry fields and `body` (raw markdown; names and tags via `/api/entries/{id}/…`) |
| PATCH | `/api/notes/{id}` | Change `{body}` |

The API returns the body as written; whoever renders it (the UI, Phase 9) sanitises it
with nh3 (brief §12). Nothing renders markdown in this slice.

## Export
`notes.md`, title "Ghi chú": Tiêu đề · Tên khác · Tag · Yêu thích · Cập nhật (date) ·
Nội dung (the whole body on one line, by the renderer's rule: line breaks become spaces).
Sorted by title in Vietnamese order, as every export.

## Privacy notes
- Reads through `entry_rows` / `get_entry`; the body is the note's own text and follows
  its sensitivity (search document, export row, canary), never another entry's.
- Canary: PRIVATE notes (NSFW, override) with `CANARY-PRIVATE` in title and body;
  probes for every endpoint above, writes included; the export and module search too.
- No link to other entries in this slice, so no link rule applies.

## Tests (written first)
Body rules (NFC, CRLF → LF, trim, empty allowed, the limit and its message); create and
update (only `body`, empty change writes nothing, PUBLIC-mode refusal of a PRIVATE note,
hidden/trashed → 404); order (updated, then created); tag and favourite filters with a
hypothesis property (PUBLIC list equals the list without hidden entries); search by body
and by title; dedup kind; export columns and one-line body; admin goes through services,
excerpt (80 characters, "…" when cut), no rating field; the "Chủ đề" seed (insert-only,
fixed id); canary over every endpoint; `SYNC_TABLE` entry.

## Deferred
- Rendering markdown (Reader parser, Phase 8; UI, Phase 9); links between notes
  (`[[…]]`) and backlinks (Phase 8); images in notes (`media`, slice 3); notes in
  collections (slice 2); notes as a RAG source (Phase 8); importing notes from `.md`
  (import 2).
