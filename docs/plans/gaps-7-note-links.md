# Plan: notes that link to each other, and their laid-out page

**Goal**: `[[Tiêu đề]]` in a note leads to that note; "Xem trình bày" shows the note laid out; a note says where it is mentioned; a changed title breaks no link.
Spec, read first: `docs/modules/small-gaps.md` → How the owner uses it (4), 2. Notes (all but "Pictures in the text", the next plan), API (`/api/notes/{id}/page`), Texts (Nội dung, without its last sentence). After `gaps-6-markdown.md`.
Approved: one new table (`knowledge.NoteLink`), local. No data migration: existing notes get their rows from `vault.indexing.rebuild_index`, which the command `rebuild_search_index` calls. No dependency.

## Code
- `shared/markdown/render.py`: `render_page` gets the wordings and the labels from the caller, the Reader's HTML stays byte for byte the same:
  - `RenderTexts` (frozen, defaults = today's Reader texts) for: missing page, missing heading, other file, remote image, file embed; and a mark after an embedded page link ("" in the Reader).
  - `RenderLink.title`: when set and the link has no alias, it stands in place of the typed target ("Tiêu đề mới > Mục").
- `knowledge/models.py` `NoteLink`: `note` (FK, CASCADE), `target` (normalised name, indexed), `order`; unique (note, order). Local: in `test_outbox_complete.py` as NOT_SYNCED, "worked out from the note's text on each machine".
- `knowledge/links.py`: `refresh_links(indexed)`, registered with `vault.index_hooks`, so that a write, a received record, a restore and a rebuild all pass through it. For a note: `parse_page`, wikilinks only (`markdown=False`, a target that is not empty), `normalize_name`; a target longer than a name or empty after it is left out; rows replaced only when they differ. A trashed note keeps its rows.
- `vault/services/names.py` `rename_entry`: a registry `vault/name_keepers.py` (kind → `Callable[[UUID, str], bool]`, asked with the entry and the old normalised name): when it says yes, the old main name stays as another name instead of being deleted. `knowledge` registers "another live note links to it". `vault` imports nothing. Only a changed normalised name asks.
- `knowledge/selectors.py` (mode everywhere, notes are never NSFW):
  - `find_linked(targets, *, mode) -> dict[str, FoundNote]` (`id`, `title`, `several`): live notes by main name first, then by other names; of several the most recently updated, then the highest id. A fixed number of queries for any number of targets.
  - `outgoing(note, *, mode)`: each linked note once, in the order of the text. `backlinks(note, *, mode)`: the live notes with a link that is found to lead to this one now (not only by the same words), without itself, by title.
  - `linking_count(entry_id, normalized)`, used by the keeper and the message.
- `knowledge/page.py`: `note_page(entry_id, *, mode) -> NotePage` (`title`, `html`, `links`, `backlinks`, `shared_titles`). One `RenderLink` per link of `parse_page`: a found note; `[[#Mục]]` this note; a heading is looked up with `heading_key` in the target's text, which is read only for links with a heading; not found → missing page; a Markdown link to a file or a relative address → other file. Texts: "Chưa có ghi chú này", "Ghi chú có, mục nhỏ này không có", "Không phải ghi chú, app không mở được.", "Ảnh ngoài app, không tải.", "Tệp {tên}: app không mở được.", mark " (nhúng)".
- `knowledge/admin.py`:
  - `note/read/<uuid>` through `get_urls` (the id last, so the relative links of the renderer work), read-only, permission to view, mode from the request, unknown or trashed → 404 as elsewhere, `<title>` fixed "Ghi chú". Title, the laid-out text, "Liên kết tới", "Được nhắc tới trong" (each left out when empty), a link "Sửa ghi chú". An empty note: "Ghi chú này chưa có nội dung."
  - The edit page: the button "Xem trình bày" and the two lists. A target that several notes share: "Có {n} ghi chú cùng tên “{tên}”; liên kết mở ghi chú sửa gần nhất." on both pages of each of them, only when some note links to that name.
  - After a rename that kept the old title: "Giữ tên cũ làm tên khác vì có {n} ghi chú đang liên kết tới."
  - Help of Nội dung as in the spec's Texts, without the sentence about pictures.
- The `.reader-html` rules move from `reader.css` to a file both use (`vault/static/vault/markdown.css`), class name unchanged.
- API: `GET /api/notes/{id}/page` → `{html, links: [{id, name}], backlinks: [{id, name}]}`, always PUBLIC as the rest of notes; hrefs as the renderer gives them.

## Tests first
- `knowledge/tests/test_links.py`: rows for each form, none from code, comments or a Markdown link; the same after an edit, an import, a received record, a purge; no second write when nothing changed. Matching: case, punctuation, accents differ, NFD; main name before other names; several; trashed, restored; a link to itself is no backlink.
- Renaming, from the admin and through the names API: linked → the old name stays and the link still leads there; not linked → gone as today; only case changed → one name; back to the old title → no double name; a new note with the old title takes the links over; another kind (a story) renames as today.
- Page: each row of the spec's table; alias, title of now, heading found and not found; `<script>`, `javascript:`, an image from the web: nothing loaded or run; two notes linking to each other; 300 links: fixed number of queries.
- Reader: its stored HTML is the same as before for all its render tests.
- API, 404s; the message of the rename; `test_owner_text.py`; canary probes for the page and the endpoint (an NSFW story of the same title as a link target is never found, named or counted); two machines: a received note has its links, a received rename keeps working.

## Checks to run
`backend/apps/knowledge/tests`, `backend/apps/reader/tests`, `backend/apps/vault/tests` for names and index, `backend/tests/test_reader_*.py`, `test_markdown_sections.py`, `test_migrations.py`, `test_outbox_complete.py`, `test_owner_text.py`, `test_architecture.py`; the canary scan with `-k "note or reader"`; the light `check.py` steps.

## Done when
Walk-through 4 of the spec works in the admin, and renaming "Chọn hạt cà phê" keeps the link. A behaviour the spec leaves open: stop and report.
