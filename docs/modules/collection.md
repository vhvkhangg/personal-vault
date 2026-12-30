# Collection (`collection`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 7 slice 2
([roadmap.md](../roadmap.md) → Phase 7). Built on the vault core (names, tags, trash,
search, dedup, link rows: [vault.md](vault.md)) and the admin kit of notes
([vault.md](vault.md) → Phase 7).

## Purpose
The owner's ordered lists (Bộ sưu tập) of entries of any kind: "Top 10 truyện cổ trang",
"Phim xem dịp Tết", "Tài khoản nấu ăn hay". A collection has a title, an optional
description and items in the owner's order, each with an optional note; the same entry
may sit in many collections.

## NSFW
Normal and NSFW collections are separate (owner, 2026-12-23): a normal one holds only normal entries, an NSFW one only NSFW ones.
An NSFW collection is made and seen only with the PIN. Rules: [privacy.md](../privacy.md).
- Adding an entry of the other kind: "Bộ sưu tập thường chỉ chứa mục thường." / "Bộ sưu tập NSFW chỉ chứa mục NSFW."
- **An entry that is marked NSFW, or cleared, leaves the collections of the other kind** in the same transaction (`vault.mark_hooks`),
  each item a recorded delete; the admin says "Đã lấy mục này khỏi {n} bộ sưu tập." (those in the trash count too).
- **A collection changes its mark only while its page shows no item**: "Lấy hết các mục ra trước khi đổi dấu NSFW của bộ sưu tập." Rows
  the page does not show (the entry is in the trash) go with the change.
- Two machines can leave a mixed row (one marks an entry while the other adds it). `item_rows` shows it in neither mode, so it is never
  counted, ordered or exported; it shows again if both ends get the same mark.

## How the owner uses it (admin)
1. **Tạo bộ sưu tập.** Bộ sưu tập → Thêm. Tên `Top truyện cổ trang`; Mô tả `Đọc lại
   được nhiều lần.`; under "Các mục", row 1: Mục `Truyện A (Truyện)`, Ghi chú `Hay nhất,
   đọc lại ba lần`; row 2: Mục `Phim B (Phim)`. Lưu → the list shows Tên "Top truyện cổ
   trang", Số mục 2, Tag empty, ★ empty, Cập nhật "13/12/2026 15:10". Opening it shows
   the items numbered 1 `Truyện A (Truyện)` "Hay nhất, đọc lại ba lần", 2 `Phim B (Phim)`.
2. **Đổi thứ tự, thêm, bỏ.** The owner opens it, types `1` in the Thứ tự of `Phim B`,
   adds a row `Ghi chú C (Ghi chú)` with Thứ tự empty, ticks Xóa on `Truyện A`, saves →
   1 `Phim B`, 2 `Ghi chú C`. `Truyện A` is still a story; only the item is gone.
3. **Không nhận được.** Adding `Phim B` again (a saved row or another new row has it)
   shows under that row "Mục này đã có trong bộ sưu tập."; picking a collection shows
   "Bộ sưu tập không chứa bộ sưu tập khác." (the Mục list does not offer collections;
   the API refuses them). Nothing is saved; the owner fixes the row and saves again.
4. **Bộ sưu tập NSFW.** With the PIN the owner adds a collection, ticks NSFW and picks `Truyện D`, which is NSFW. Picking a
   normal story there is refused on its row. Later the owner clears the mark of `Truyện D`: "Đã lấy mục này khỏi 1 bộ sưu tập."
5. **Mục vào thùng rác.** Deleting `Phim B` (to the trash) removes it from every
   collection's list and count; restoring it brings it back near its old place. Purging
   it from the trash removes its items for good.
6. **Khi chưa nhập PIN** an NSFW collection is absent from every list, search, count and export, and its address answers 404; a dedup
   match gives only the fixed text.

### Admin texts and layout
Vietnamese, one message per rule, the same text in the API.
- Section "Bộ sưu tập" (app), model "bộ sưu tập" (singular and plural); item model
  "mục trong bộ sưu tập".
- Form, in this order, on add and on edit (the note admin kit):
  - **Tên** (the primary name): help "Ví dụ: Top truyện cổ trang. Hai bộ sưu tập trùng
    tên vẫn lưu được." Empty or invalid → the vault's name message (`InvalidName`).
  - **Mô tả** (a text box, 5 lines): help "Không bắt buộc, ví dụ: Đọc lại được nhiều
    lần." Too long → "Mô tả dài quá 2 000 ký tự."
  - **Tag** (grouped check boxes), **Yêu thích**, and with the PIN **NSFW**.
  - **Các mục** (a table under the form, title "Các mục"): one row per item, in order,
    with **Thứ tự** (the number shown, 1, 2, 3…), **Mục** ("Tên (Loại)", read-only on
    saved rows), **Ghi chú** (a 2-line text box) and **Xóa**; three empty rows to add.
    Help above the table: "Thêm mục ở dòng trống. Đổi thứ tự bằng cách gõ số: mục gõ 1
    lên đầu. Để trống Thứ tự: mục mới đứng cuối." No item yet: the table shows only the
    empty rows.
  - A new row's **Mục** lists every live entry with the collection's mark except collections (a new collection offers both kinds with
    the PIN, since its box can still change; the box decides on save), as "Tên (Loại)"
    (Loại = the kind's model name with a capital: Truyện, Phim, Người, Tài khoản, Ví,
    Ghi chú), sorted by name in Vietnamese order; help "Mục cần có sẵn trong module của
    nó, ví dụ thêm truyện ở Truyện → Thêm."
  - **Ghi chú** of an item: help "Không bắt buộc, ví dụ: Hay nhất phần 2." Too long →
    "Ghi chú của mục dài quá 1 000 ký tự."
  - **Thứ tự** out of range → "Thứ tự từ 1 đến 32 767."
- One that fills itself (owner's walk-through and rules: [small-gaps.md](small-gaps.md) → 3): on the add page "Cách xếp mục" and the section
  "Điều kiện" stand before the table, and a small script (`static/collection/filling.js`) shows the part that belongs to the choice; the page
  works without it. On the edit page the choice is text, and "Các mục" a read-only list of the first 200. "Chọn ít nhất một điều kiện." stands
  at Loại. The rule is written only when one of its boxes changed; a tag of it that appeared or went while the page was open refuses the save as stale.
- List columns: Tên · Số mục · Tag · ★ · Cập nhật (dd/mm/yyyy HH:MM, Vietnam time).
  Filters: tag and yêu thích (the kit's). Order: most recently updated first, then newest
  created. Empty list: Django's usual "0 bộ sưu tập" with the Thêm button.
- Cập nhật is the collection's own: changing its items does not change it (an item is a
  link row and leaves both ends alone, [sync.md](sync.md) → Slice 1).
- No rating, as for notes; ★ Yêu thích marks the ones that matter.
- Deleting moves the collection to the trash; its items wait with it.
- Every error of the table shows before anything is written (the form checks the
  service rules first); a save writes all of it or nothing.
- If the items changed elsewhere while the form was open (another tab, a sync), saving
  shows "Các mục vừa thay đổi ở nơi khác. Hãy tải lại trang rồi sửa lại." and writes
  nothing.

### How typed numbers become the order (one rule)
On save, after removals: each kept or new row has a typed Thứ tự or none. Rows are sorted
by typed number; among equal numbers a row whose number is new (changed, or typed on a
new row) comes before one that kept it, then by the old order, then new rows in the
order typed; rows with no number go last, in the order typed. The result is numbered
1, 2, 3… again. Example: items 1 A, 2 B, 3 C, 4 D; the owner types `2` for D →
1 A, 2 D, 3 B, 4 C.

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Collection` (bộ sưu tập) | `Entry` | `description` (text "mô tả", may be empty, ≤ 2 000 characters) | Title = the primary name; aliases, tags, favourite, trash from the vault. `rule` (JSON, null = filled by hand): the conditions of one that fills itself ([small-gaps.md](small-gaps.md) → 3) |
| `CollectionItem` (mục trong bộ sưu tập) | — (links a collection and an entry) | `collection` (FK `Collection`, CASCADE), `entry` (FK `vault.Entry`, CASCADE), `note` (text "ghi chú" ≤ 1 000, may be empty), `position` (positive integer: the stored order, not a rank; ranks stay 1–32 767), `rev` | Unique (collection, entry), message "Mục này đã có trong bộ sưu tập."; ordered by `position`, then id |

- `description` and `note` are stored NFC, LF line ends, trimmed (the note body rule).
- `CollectionItem` is a link row: its own `rev`, both ends unstamped, read through
  `vault.visible_links(ends=("collection", "entry"))`. Purging either end removes it.
- `Collection.entry_ptr` has `related_name="+"` (the clash found with notes).
- Limits (Claude, 2026-12-13): 1 000 characters for an item's note (the owner asked for
  more than 200: a short paragraph), 2 000 for a description; both keep sync bundles and
  the search index small.

## Use cases (services)
`collection`:
- `create_collection(*, mode, now, names, description, nsfw)` and
  `update_collection(entry_id, *, mode, now, changes)` (only `description`, and `rule` of one made with a rule; any other
  key → `InvalidCollectionChange`, "Bộ sưu tập chỉ đổi được mô tả và điều kiện."): as `create_note` / `update_note` (`InvalidCollection`
  "Mô tả dài quá 2 000 ký tự."; the PUBLIC-mode refusals; an empty or same change writes
  nothing).
- `check_item_entry(entry, *, nsfw)`: a collection → `NestedCollection` ("Bộ sưu tập không chứa
  bộ sưu tập khác."); the other mark → `NormalEntriesOnly` / `NsfwEntriesOnly`. `check_new_mark(collection_id)` and
  `take_out_before_mark(entry, nsfw)`: the rules under NSFW. `clean_item_note(text)`: the text rule, too long →
  `InvalidItemNote` ("Ghi chú của mục dài quá 1 000 ký tự."). `check_rank(value)`: an int
  1–32 767, else `InvalidItemPosition` ("Thứ tự từ 1 đến 32 767."). The admin form calls
  these, so its messages are the services'.
- One that fills itself: `clean_rule(rule, *, mode)` checks the conditions; making it takes `rule`, and `FillingIsFixed` / `FillsItself` refuse a change of the way it is filled and an item put in by hand. Its reads are `members`, `count_items`, `rule_problem`, `rule_text`; the texts: [small-gaps.md](small-gaps.md) → Texts.
- `add_item(collection_id, *, mode, entry_id, note="", position=None) -> CollectionItem`:
  both ends resolve by mode (hidden, trashed or missing → not found, 404); the three
  checks; a duplicate → `DuplicateCollectionItem` (the constraint message). Goes after the
  last item this mode sees, or at `position` (a rank; a rank past the last means last).
  Order needs no PIN: a collection has no hidden items.
- `update_item(item_id, *, mode, changes) -> CollectionItem`: keys `note`, `position`
  (any other → `InvalidCollectionItem`, "Mục chỉ đổi được ghi chú và thứ tự."); resending
  the rank shown writes nothing; a move numbers the shown items
  1, 2, 3… again (only rows whose number changes are written); a same note writes
  nothing.
- `remove_item(item_id, *, mode)`.
- `reorder_items(collection_id, *, mode, item_ids)`: `item_ids` must be exactly the collection's visible
  live items, else `ItemsChanged` ("Các mục vừa thay đổi ở nơi khác. Hãy tải lại trang
  rồi sửa lại."); numbers them 1, 2, 3… in that order; writes only changed rows.
- `order_by_typed_numbers(rows)`: the pure rule above. Input rows carry a key, the typed
  number or `None`, and the old rank or `None` for a new row; output: the keys in order.

## Reads (selectors)
- `list_collections(*, mode, tag_ids, favorite)`: most recently updated first, then
  newest created, through `entry_rows`, each with `item_count` (visible live items).
- `get_collection(entry_id, *, mode)`: hidden, trashed and missing look alike (404).
- `list_items(collection_id, *, mode)`: visible live items in order (position, then id),
  each with its rank (1, 2, 3… among those this mode sees), the entry's id, primary name,
  kind and kind label, and the note. `get_item(item_id, *, mode)`: hidden end, trashed
  end or missing → not found.
- `collections_holding(entry_id, *, mode)`: the collections whose page shows this entry, by name; the box
  "Nằm trong bộ sưu tập" of every entry's page ([small-gaps.md](small-gaps.md) → 3).
- `addable_entries(*, mode, nsfw)`: what the admin's Mục list offers (live entries this mode
  sees with that mark, `None` for both, collections excluded, Vietnamese name order).
- Search: module search `module="collection"`; the search source adds the description,
  never an item's name or note.
  Dedup kind `collection.collection`.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/collections` | List (query `tags`, `favorite`), paged, with `item_count` |
| POST | `/api/collections` | Create `{names, description, rule}`; under `/api/nsfw/` it is NSFW |
| GET | `/api/collections/{id}` | Detail: the entry fields, `description`, `item_count` |
| PATCH | `/api/collections/{id}` | Change `{description, rule}`; `rule` is taken, not answered (that comes with the UI) |
| GET | `/api/collections/{id}/items` | The visible items in order (answers whole): `{id, rank, note, entry: {id, name, kind, kind_label}}` |
| POST | `/api/collections/{id}/items` | Add `{entry, note, position}` |
| PATCH | `/api/collection-items/{id}` | Change `note`, `position` |
| DELETE | `/api/collection-items/{id}` | Remove (204) |

The services' errors map to 400 with their message; not found → 404 for every hidden,
trashed or missing id.

## Export
`collections.md`, title "Bộ sưu tập": Tên · Tên khác · Tag · Yêu thích · Cập nhật
(dd/mm/yyyy) · Điều kiện (in words, empty for one filled by hand) · Số mục · Các mục · Mô tả (one line). Các mục lists the visible items in
order on one line: "1. Truyện A (Truyện) — Hay nhất, đọc lại ba lần; 2. Phim B (Phim)"
(the note after " — " when there is one; line breaks become spaces). Claude (2026-12-13): the
notes are exported now that they hold a paragraph.

## Privacy notes
- An item is a link: shown, counted, ranked and exported only when both ends are visible,
  live and of the same mark; anything else leaves no name, count, number gap or placeholder.
- Ranks are computed among the items the mode sees, read and written (the credit rule,
  [people.md](people.md) → Slice 5 → Privacy notes).
- A duplicate refusal tells nothing in PUBLIC mode: the existing item has the same two
  visible ends.
- Known limit (as credits): an item whose entry is in the trash keeps its old position
  when the others move; restored, it returns near its old place.
- Canary: a normal collection with a leftover NSFW item (marker in the entry's name and the
  item's note) and a trashed item; NSFW collections, live and trashed (marker in name and description); probes for every endpoint, writes, module search, dedup and the
  export; the PUBLIC `item_count` equals the number of visible items.

## Tests (written first)
Description and note rules (NFC, CRLF → LF, trim, empty allowed, limits and messages);
create and update (only `description`, no-op writes nothing,
hidden/trashed → 404); add (last by default, at a rank, past the last means last, every pair of marks, duplicate, a collection refused, a hidden entry → 404);
update (resend writes nothing, move renumbers, other keys refused);
remove (both modes); `reorder_items` (exact set, `ItemsChanged`, writes only changed
rows); `order_by_typed_numbers` (walk-through 2, the D → 2 example, ties,
new rows, empty numbers) with a hypothesis property (the result is a permutation of the
input keys); `list_items` and `item_count` in both modes with a hypothesis property over
item marks (PUBLIC ranks are 1…k with no gap, k = visible items); trashed,
restored and purged ends; search by description, not by an item's name or note; dedup
kind; export columns, the item line; admin walk-throughs 1–3
through the services (the form errors before any write, `ItemsChanged` on a stale form);
canary; `SYNC_TABLE` and the owner-text checks cover both models.

## Deferred
- Which collections an entry is in, on other entries' pages (owner, 2026-12-13: with the
  UI, Phase 9); drag-and-drop ordering (UI); a collection's cover image (`media`,
  slice 3); importing collections (import slices).

Decisions (owner, 2026-12-13): no collection inside a collection; an optional note per
item, longer than 200 characters (Claude set 1 000); an optional description; "Nằm trong
bộ sưu tập" on other pages waits for the UI; no rating, ★ Yêu thích, as for notes.
Settled in the build (reviews 2026-12-14): the stored `position` is a 64-bit integer (on
SQLite the same column as a small one; it may pass the rank limit after many appends,
and only ranks are ever shown or compared). The admin form detects a stale table by a
fingerprint of the items' ids and revs, checked in the form validation, which runs under
the admin's IMMEDIATE write transaction, so nothing can change between the check and
the save. The table skips Django's per-row constraint check: the form checks duplicates
over the rows kept after Xóa, so removing an item and adding the same entry again in one
save works.
