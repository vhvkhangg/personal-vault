# Plan: a collection that fills itself by conditions (2: the admin pages)

**Goal**: the owner makes "Truyện · HE · từ 8 điểm" on the page Bộ sưu tập → Thêm.
Spec, read first: `docs/modules/small-gaps.md` → How the owner uses it (6), 3. Collections → "Filled by conditions", Texts, Privacy; `docs/modules/collection.md` → How the owner uses it. The services and selectors are there (`collection/rules.py`, `services.clean_rule`, `selectors.members`, `rule_problem`, `rule_text`) and do the work: no rule is checked twice. No model, no migration, no dependency.

## Admin
- Add page: "Cách xếp mục" (two choices, the first ticked), then a fieldset "Điều kiện" with Loại, Có đủ các tag, Không có các tag, Điểm từ, Yêu thích, Trạng thái, Xếp theo, then the table "Các mục". A small static script shows the part that belongs to the choice and disables the boxes of the other, not the table's hidden management fields. Without the script both show: conditions with "Tự chọn từng mục" → "Chọn “Tự đầy theo điều kiện” để dùng các điều kiện này."; items with "Tự đầy" → the spec's text. Never dropped without a word.
- Edit page: the choice as text; a self-filling one has the conditions and a read-only table (Thứ tự, Mục as a link, Loại), the first 200 and then "Còn {n} mục nữa."; empty: "Chưa có mục nào hợp điều kiện."; a hidden or deleted tag: the spec's text above the table, and above the conditions "Lưu điều kiện mới thì tag không thấy bị bỏ ra, danh sách có thể rộng hơn." (never which tag or whether it exists). A rule that cannot be read: its text above the table, the boxes empty, written only when one is filled. The rule is written only when one of its boxes changed.
- Tag boxes as on every form (grouped). Column "Số mục" as now.

## Tests first
- Add: by hand as before; each condition reaches the rule; every refusal stands at its own box and keeps what was typed; both mixed cases say their text and save nothing.
- Edit: the choice cannot be changed, not by a hand-made POST either; no box changed → the rule is not written, also with a tag this mode does not see or one that is deleted; one box changed → the whole new rule, without the tag not seen, whose text stood on the page.
- The read-only table: order, links, 200 and "Còn {n} mục nữa.", empty, unreadable rule, hidden tag.
- By hand: same HTML of the edit page's table; `test_marks.py`, `test_items.py` unchanged.
- Marks: a normal one opened with the PIN lists no NSFW entry and offers no NSFW-only tag as a name in PUBLIC; the page made with the PIN and sent after the lock.
- The script is a static file, no inline code; the pages work without it. Owner texts; canary probes for the add page, the edit page and their POSTs.

## Checks to run
`backend/apps/{collection,vault}/tests`, `backend/tests/test_architecture.py`, `test_owner_text.py`; the canary scan with `-k collection`; the light `check.py` steps.

## Done when
Walk-through 6 of the spec works in the admin. A behaviour the spec leaves open: stop and report.
