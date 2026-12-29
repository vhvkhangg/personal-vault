# Plan: no id where the owner reads

**Goal**: the pages of the admin say a record's name, or nothing, where Django writes `str(obj)`; for most records that is an id (`01a2c2f8-…`), which tells the owner nothing.
Seen while trying the app: the green line after saving, the heading and the path of an edit page, the questions before deleting. `__str__` stays the id everywhere (`.claude/rules/privacy.md`: logs and the history store it). No model, no migration, no dependency.

## Code
- **Messages without a name**, by our own `backend/locale/vi/LC_MESSAGES/django.po` (it goes before Django's; `uv run python scripts/compile_messages.py`): the placeholder is left out, so no code changes.
  - added: "Đã thêm {name}."; "… Bạn có thể sửa tiếp bên dưới."; "… Bạn có thể thêm {name} khác bên dưới."
  - changed: "Đã lưu {name}." and the same two endings; the text of saving nothing new stays as it is.
  - deleted: "Đã xóa %(name)s."; several: "Đã xóa %(count)d %(items)s."
  - "Select this object for an action - {}" (screen readers): "Chọn mục này"; "Change history: %s": "Lịch sử thay đổi".
- **Entries go to the trash**: `EntryAdminMixin` says "Đã bỏ truyện vào Thùng rác." and for several "Đã bỏ 3 truyện vào Thùng rác.", as `media/admin.py` does for pictures: one way for both, not a second one.
- **The name on a page**: `vault/admin_kit.py` `record_name(self, obj) -> str` on `StaleFormMixin`: an entry's primary name ("—" when it has none); for another record the admin of its module says it, from what its list already shows (chapter "Chương 12", ledger entry "30/12/2026 · Ăn uống · 45.000 VND", credit "Tên người · Đạo diễn"); a real `__str__` (tag, country, platform, ward) stays. Without an answer: the kind ("chương").
  - Used for: the heading under the title (`subtitle`), the last step of the path (`users/templates/admin/change_form.html`, `delete_confirmation.html`, `object_history.html`), the lines of `get_deleted_objects`, one and several, those deleted with it included, and the lines of refusals.
  - The object is always the one the page read in its mode, and every name of a linked record is read by a selector with that mode: no name that the page itself does not show already.
  - Never in `<title>`, an address, a log or `LogEntry`.
- Questions: one entry: "Bỏ truyện “Truyện A” vào Thùng rác?"; several: "Bỏ 3 truyện này vào Thùng rác?" and their names. Refusals and `Xóa hẳn …` of `StaleDeleteMixin` keep their texts.

## Tests first
- **One test over the whole admin registry**: for every registered model a made-up record (the factories of the modules; a model without one is named in the test with its reason), and for each page that exists (list, edit, delete, delete several, history, and the page after saving, adding and deleting): the **visible text** holds no UUID. Links, hidden fields and attributes may. It says which page and model failed. New modules are covered by themselves.
- Attributes a screen reader reads (`aria-label`, `alt`, `title`) hold no UUID either.
- `<title>` of every such page is "Personal Vault"; `LogEntry.object_repr` is still the id.
- NSFW: heading, path, question and message of an NSFW story with the PIN show its name; after "Đóng NSFW" nothing of it is on the next page; a normal page naming a linked NSFW record names nothing (canary: probes for edit, delete and history pages exist already, they must stay green).
- A name with `<b>`, a name of 300 characters (cut in the path as Django does), an entry without a name.
- The texts above, one, several, "lưu và sửa tiếp", "lưu và thêm mới".
- `test_owner_text.py`: the new texts; the compiled `.mo` matches the `.po`.

## Checks to run
The admin tests of every module, `backend/apps/{vault,users,media}/tests`, `backend/tests/test_owner_text.py`, `test_architecture.py`; the canary scan with `-k admin`; the light `check.py` steps.

## Done when
Adding, saving and deleting a place never shows an id. A page that needs a behaviour not said here: stop and report.
