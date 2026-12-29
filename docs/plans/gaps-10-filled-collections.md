# Plan: a collection that fills itself by conditions

**Goal**: "Truyện · HE · từ 8 điểm" is a collection nobody has to fill.
Spec, read first: `docs/modules/small-gaps.md` → How the owner uses it (6), 3. Collections → "Filled by conditions", API, Texts, Where it goes, Privacy; `docs/modules/collection.md`. After `gaps-9-held-in.md`. Approved: an additive migration (`Collection.rule`), one new field in the bundle.

## The rule
- `Collection.rule`: `JSONField(null=True, blank=True, default=None, editable=False)`, "điều kiện". Always all seven keys, lists sorted without doubles:
  `{"kinds": [], "tags": [], "without_tags": [], "rating_from": null, "favorite": false, "statuses": [], "order": "name"}`; order: `name`, `rating`, `newest`.
- `collection/rules.py`: a frozen dataclass `Rule` with `from_json`, `to_json`. `clean_rule` in `services.py`: unknown key, kind, status or tag of this mode, wrong type, rating outside 1–10, more than 50 of a list → refused; no condition ("order" alone is none) → "Chọn ít nhất một điều kiện."; a tag on both lists → its text in the spec.
- A stored rule that cannot be read (a newer app) never breaks a page: the list is empty and the page says "Không đọc được điều kiện của bộ này. Sửa điều kiện để chọn lại."

## Members
- `vault/entry_statuses.py` (Pattern: Registry): kind → its choices and `Callable[[Collection[str]], QuerySet]` of the ids with one of these statuses. `fiction`, `film` and `location` register; the form's seven choices come from it.
- One selector in `vault` for entries by kinds, all of the tags, none of the tags, rating, favourite and statuses, built on `entry_rows`; a tag this mode cannot see gives an empty list, for wanted and unwanted tags alike.
- `collection/selectors.py`: `members(collection, *, mode)`: that selector, collections left out, `nsfw` equal to the collection's own mark in both modes. `list_items`: a self-filling one gives its members with rank 1…k, no note, `id` None (`CollectionItemOut.id` becomes optional). `rating`: highest first, without a rating last; `newest`: by `created_at`; ties by name (`vietnamese_sort_key`), then id.
- `item_count`: for a self-filling one counted by one query each, only for the rows of the page shown (admin list, API). A hand-made one keeps the annotation.
- `collections_holding`: the self-filling ones that the entry fits, `filled` True, on the page "(tự đầy)" after the link.
- Export: column "Điều kiện" after "Cập nhật", `rule_text(rule, mode=…)`: `Truyện, Phim · HE · không có: Buồn · từ 8 điểm · ★ · Đã đọc/xem · xếp theo Điểm cao trước`; a tag not seen here: "(một tag không thấy)". By hand: empty.

## Writes
- `create_collection(…, rule=None)`; `update_collection` takes `rule` for one that has one. By hand → rule, or rule → null: "Cách xếp mục chọn lúc tạo nên không đổi được." The old text for other keys becomes "Bộ sưu tập chỉ đổi được mô tả và điều kiện." The same rule again writes nothing.
- `add_item`, `reorder_items` on a self-filling one: the spec's text. Its mark changes at any time.
- Sync: the first JSON field of a synced record. Test a push, an apply and a conflict; two JSON values are the same whatever the order of their keys. `sync/hooks.py`: a registry for the words of a field (`(label, field)` → value, mode → text), used by the comparison, the conflict and the "Bản cũ" pages; `collection` registers `rule_text`. `sync` imports no module.

## Admin
- Add page: "Cách xếp mục" (two choices, the first ticked), then a fieldset "Điều kiện" with Loại, Có đủ các tag, Không có các tag, Điểm từ, Yêu thích, Trạng thái, Xếp theo, then the table "Các mục". A small static script shows the part that belongs to the choice and disables the boxes of the other, not the table's hidden management fields. Without the script both show: conditions with "Tự chọn từng mục" → "Chọn “Tự đầy theo điều kiện” để dùng các điều kiện này."; items with "Tự đầy" → the spec's text. Never dropped without a word.
- Edit page: the choice as text; a self-filling one has the conditions and a read-only table (Thứ tự, Mục as a link, Loại), the first 200 and then "Còn {n} mục nữa."; empty: "Chưa có mục nào hợp điều kiện."; a hidden or deleted tag: the spec's text above the table. The rule is written only when one of its boxes changed.
- Tag boxes as on every form (grouped). Column "Số mục" as now.

## Tests first
- Each condition alone, fits and does not; two together; kinds without rating or status; "none ticked"; every refusal; the three orders with ties.
- Tomorrow's story is in; its tag, rating, status or trash changes → out; no outbox row for the collection.
- Marks: collection × entry × mode × trash, all combinations; the count equals the list; an NSFW entry that meets the conditions of a normal one shows and counts nowhere, with the PIN either.
- A tag deleted, or on NSFW entries only, wanted and unwanted: empty, never wider; saving Mô tả keeps the rule.
- By hand: everything as before, same HTML of the edit page's table; `test_marks.py`, `test_items.py` unchanged.
- API: create, patch, both refusals, items without `id`; sync round trip, conflict in words, "Lấy lại"; migration forward and back; export.
- 30 self-filling collections in the list: at most one query more for each. Canary: the two collections the spec names, probes for writes.

## Checks to run
`backend/apps/{collection,vault,sync,portability}/tests`, `backend/tests/test_migrations.py`, `test_outbox_complete.py`, `test_architecture.py`, `test_owner_text.py`; the canary scan with `-k "collection or export"`; the light `check.py` steps.

## Done when
Walk-through 6 of the spec works in the admin. A behaviour the spec leaves open: stop and report.
