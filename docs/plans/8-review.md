# Plan: Phase 8 review fixes

Goal: fix what the Phase 8 whole-code review found before Phase 9 starts
(`docs/workflow.md` → Phase review). Reviewers: three `code-reviewer` runs (reader and
assistant; the Phase 6–7 modules; core and sync) and two `privacy-reviewer` runs. No
blocker and no privacy leak; seven important findings. No new dependency, no change to
the bundle format or a privacy rule. One state-only migration (item 7, approved here:
it only adds a help text). Specs: `docs/modules/assistant.md`, `reader.md`, `sync.md`,
`vault.md`, `finance.md`; Claude has already updated their texts to match the items
below, and fixed the doc drift the reviewers found.

Work in the order below, one commit per item (`fix(<app>): …` or `refactor(<app>): …`),
tests first. Done when every item and the nits you take are done,
`uv run python scripts/check.py` is green, and the report lists each nit you left with
its reason.

## Review

### 1. important: one create path for named entries (a privacy rule in one place)
Every entry create service repeats the same steps: refuse an empty name list,
`refuse_public_pin`, `create_entry`, `ensure_still_visible`, `add_names`
(`knowledge/services.py:30-48`, `collection/services.py:94-116`, `feed/services.py:100-114`
and `130-147`, `location/services.py:199-218`, `vault/services/works.py`,
`film/services.py:159`, `people/services/people.py:197`, `people/services/accounts.py:199`).
The rule "a PUBLIC-mode create never makes a PRIVATE entry" lives in eight copies
(coding-principles → DRY). A Phase 9 module copying one and dropping
`ensure_still_visible` would let `POST` with `nsfw: true` in PUBLIC mode make a hidden
entry; the canary scan watches reads, not this.
Fix: `vault.services.create_named_entry(model, *, mode, now, names, nsfw=False,
sensitivity_override=None, **fields) -> UUID` runs those steps in that order and
returns the new id; export it from `vault.services`. Every create service above calls
it once, after cleaning its own fields, then re-reads through its own selector. A
module with its own empty-names exception (people) checks before calling; the helper
raises `vault.InvalidName`. If a create service has a step between these (finance
wallets, film links), keep that step after the call and say where in the report.
Tests: the helper refuses a PUBLIC pin and an NSFW create in PUBLIC mode (nothing
written, no outbox row), raises `InvalidName` on no names, keeps name order with the
first primary. An architecture test: `create_entry` is called only inside `vault`
(allow-list with a reason for any caller that must stay; list them in the report).

### 2. important: the shared entry admin is copied five times
`save_model` (`knowledge/admin.py:112-128`, `location/admin.py:287-300`,
`collection/admin.py:294-315`, `feed/admin.py:121-135` and `374-391`), `get_form`
setting `form.mode` (knowledge:76-81, collection:247-256, feed:78-83 and 330-335,
location:207-212; `vault/admin.py:106-110` already has `_form_with_mode`), and the tag
column with its `get_changelist_instance` annotation (knowledge:83-102,
collection:266-284, feed:337-364) all repeat the shared kit's order. A change to that
order (for example sensitivity before the rename) reaches four copies and misses one.
Fix, in `vault/admin_kit.py` (`# Pattern: Template Method`):
- `EntryAdminMixin.save_model` does the shared order; each module admin defines only
  `update_from_form(request, obj, form, *, mode) -> None` and
  `create_from_form(request, obj, form, *, mode) -> Entry` (its own fields, through its
  services). Edit: update, `save_entry_extras`, `save_sensitivity`. Add: create (with
  `nsfw` and `sensitivity_override`), `save_entry_extras`, `obj.pk = saved.pk`.
- `EntryAdminMixin.get_form` sets `form.mode`; `vault/admin.py` uses it too.
- One tag column with its changelist annotation, and the ★ column, in the mixin.
- `shared/clock.py: local_text(value: datetime | None, *, zone: tzinfo) -> str`
  ("%d/%m/%Y %H:%M", "—" for None) replaces the six `strftime` copies
  (knowledge, collection, location, feed, media, reader admins); item 3 uses it.
Tests: the existing admin tests of the five admins stay green unchanged; one test for
`local_text` (a UTC value shown in Asia/Ho_Chi_Minh; None).

### 3. important: the conflict page shows internal names and raw values
`sync/selectors.py:225-250` (`_row_fields`, `_flat`), shown by
`sync/templates/sync/conflict_change_form.html:14`. "Trường" is filled from
`column.attname`, child groups from the model label, values from `str(to_python(…))`.
A ledger entry edited on both machines shows `wallet_id`, `category_id`, `flow =
expense`, `vault.entryname` with `entry_id=…, normalized=…, is_primary=True`; the owner
cannot tell what differs (finance.md → Slice 1b rules 1 and 7).
Fix (spec: sync.md → Slice 5 → "What the page shows"):
- Label: `capfirst(field.verbose_name)`; a child group: `capfirst(verbose_name_plural)`.
- Leave out the primary key, `rev`, `kind`, `normalized`, `sha256`, `key` and, in a
  child row, its foreign key to the owning entry.
- Value: a choice → its label; a boolean → "Có"/"Không"; empty or None → "—"; a
  datetime → `local_text`; a foreign key to an entry → its primary name from
  `vault.selectors.dedup_primary_names(ids, mode=mode)`, or "(chưa có ở máy này)" when
  missing; another foreign key → the target's `name` field when the model has one,
  else the stored id. Everything else as today (amounts stay in the smallest unit: the
  spec's Known limit).
- A child row reads "Tên: Mèo · Tên chính: Có", rows joined by " | " as today.
Tests: an entry conflict and a ledger-entry conflict page contain no `_id`, no
`vault.` and no `normalized`, show "Ví" with the wallet's name and "Loại" with
"Chi"; a link to an entry missing here shows "(chưa có ở máy này)".

### 4. important: conflict-resolution messages are not sentences
`sync/services/resolve.py:53-96`: `ResolveError.message` and its subclasses start lower
case with no full stop (shown by `sync/admin.py:199,208`), and `test_owner_text.py:111-123`
only checks `public_message`, so the gate never saw them.
Fix: rename `message` to `public_message` (update the two uses in admin) with these
texts (sync.md → Slice 5 → Messages):
- `ResolveError` "Chưa giải quyết được xung đột này."
- `ConflictNotFound` "Không tìm thấy xung đột này."
- `ConflictStale` "Bản ghi vừa thay đổi hoặc xung đột đã đóng. Xem lại rồi chọn lại."
- `TakeMissingLink` "Chưa lấy được bản máy kia: thiếu một bản ghi mà nó liên kết tới.
  Chờ bản ghi đó đồng bộ về rồi chọn lại."
- `TakeDeleteNotSent` "Chưa lấy được bản máy kia: máy này vừa xóa bản ghi và chưa gửi
  đi. Đồng bộ trước rồi chọn lại."
- `TakeLinkDeleted` "Chưa lấy được bản máy kia: nó liên kết tới một bản ghi đã xóa ở
  máy này. Chọn “Giữ bản máy này” để xóa nó ở máy kia."
- `TakeClash` "Chưa lấy được bản máy kia: nó trùng hoặc vướng một bản ghi ở máy này.
  Sửa hoặc xóa bản ghi đó trước, hoặc chọn “Giữ bản máy này”."
- `IncomingRefused` "Bản máy kia có dữ liệu mà app này không nhận, nên chỉ giữ được bản
  máy này."
Tests: the existing parametrised `test_public_messages_are_vietnamese` now covers them;
the resolve tests that compare texts use the new ones.

### 5. important: a slow Ollama is reported as "Ollama is not running"
`assistant/adapters.py:125-126` turns a read timeout into `OllamaUnavailable`. On the
CPU laptop, a search during the first "Tính vector" (≈12 s per batch) waits behind a
batch, hits the 10 s query timeout (`selectors.py:276`, `:336`) and says "không kết nối
được Ollama. Mở Ollama rồi tìm lại." while the status beside it says "đang tính…".
Answers (retrieval's 120 s embed) and the vector worker say the same.
Fix: `class OllamaBusy(OllamaUnavailable)` in `adapters.py`, raised by `embed` when the
error is a `TimeoutError` or a `URLError` whose `reason` is one; every existing
`OllamaUnavailable` catch still applies, and each text gets a `case OllamaBusy()` before
it. New `WordsOnly.BUSY`. Texts (assistant.md → Texts):
- search note "Chỉ tìm theo từ: Ollama trả lời chậm (đang bận hoặc đang nạp model).
  Thử lại sau ít phút."
- vector status "Ollama trả lời chậm quá khi tính vector (đang bận hoặc đang nạp
  model). Bấm “Tính vector” sau ít phút để tính tiếp."
- answer "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Hỏi lại sau ít phút."
- `assistant_eval` stop "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Chạy
  lại sau ít phút."
The streaming answer path (`adapters.py:250-290`) keeps its deadline handling.
Tests: a fake opener raising `TimeoutError`, and one raising `URLError(TimeoutError())`,
give `OllamaBusy`; a refused connection still gives `OllamaUnavailable`; the search
note, vector status, answer and eval texts for `OllamaBusy`.

### 6. important: the ask page and the index buttons hide behind a search
`reader/templates/reader/read.html:14-21` offers only "Quét lại Ideaverse" and "Danh
sách trang", and `assistant/admin.py:32-33` keeps "Trợ lý" off the admin index. To ask
a general question or press "Cập nhật chỉ mục" (the PROGRESS owner action), the owner
must first search for something.
Fix: in `reader-actions` add "Hỏi trợ lý" (`admin:assistant_chunk_ask`) and "Chỉ mục
tìm kiếm" (GET `admin:assistant_chunk_search`, which already shows the counts, the
status and both buttons), after "Danh sách trang".
Tests: the Reader start page and a page view link to both.

### 7. important: the category name has no help text
`finance/models.py:100`, `finance/admin.py:281-290`: Tài chính → Danh mục → Thêm shows
a bare "Tên"; the 50-character limit and the sibling rule show only as errors
(finance.md → Slice 1b rule 2).
Fix: `help_text="Ví dụ: Cà phê. Tối đa 50 ký tự, không trùng tên với danh mục cùng
cấp."` on `Category.name`, with its state-only `AlterField` migration (run
`/migration-review`). Add `Category.name` to the fields `test_owner_text.py` checks.

### Nits (listed once; take the cheap ones, say which you leave)
- `assistant/answers.py:336`: `_readable` lets a job whose mode is not exactly an enum
  through; use `job.mode is not PrivacyMode.PUBLIC and mode is not PrivacyMode.PRIVATE`.
- `assistant/selectors.py:239-266`: `rank_chunks` trusts `candidates`; filter them by
  the `visible_chunks(mode=mode)` it already builds.
- `assistant/answers.py:204-205`: the 20 recent jobs are shared by both modes, so
  PRIVATE questions shorten the PUBLIC list; cap 20 per mode.
- `backend/tests/canary/probes.py:148-166`: add answer probes with `{"question": NAME}`
  and one per scope; add `POST`/`PATCH /api/feed/sources` with a hidden source's URL
  (`differential_ignore` for the constant), `PATCH /api/media/{id}` `{"is_primary":
  true}` and `POST /api/media` with `private=true` (`mutates=True`).
- `assistant_eval.py:111`: also refuse when `DATA_DIR` resolves to the real data dir.
- `assistant/selectors.py:269-278`: `search_chunks` is used only by a test; test through
  `search_vault` and delete it. `chunking.py:60`: unused `title`.
- `assistant/admin.py:77-80`, `112-113`: use `_reader_context`.
  `retrieval.py:229-236`: `_selection` (and its log line) runs twice per question.
- The source key `"ideaverse"` in `assistant/prompts.py:31`, `lookups.py:24`: use one
  constant from `reader.sources`. `answers.py:257`: reuse `vectors.NOT_CONFIGURED`.
- Thousands separator: `reader/services.py:76-82` does not group digits (spec: a space);
  `assistant/admin.py:81-84` and `shared/money.py:50` group by hand; one helper in
  `shared/text.py`.
- `read.html:17`: "Quét lại Ideaverse" on the search, ask or answer page lands on the
  start page; keep the current page.
- `assistant/templates/assistant/search.html:8`: with no result the empty text replaces
  the "Tìm thấy 0 kết quả" heading.
- `answers.py:211-218`, `358-367`: Dừng while `searching` lets the embed call run on.
- `vault/management/commands/rebuild_search_index.py:17-22`: say it also rebuilds the
  story, film and place chunks. `assistant_eval.py:108`: `--only` help example "Ví dụ:
  q01,q05".
- `vault/admin_kit.py:40`: `label="tên"` shows "tên:"; use "Tên".
- Import messages hard-code 200 000 / 500 / 50 (`knowledge/imports.py:39`,
  `portability/entry_columns.py:101`, `work_columns.py:93`): build them from the constants.
- Code only tests use: `location/services.py:237` `load_admin_units`,
  `media/services.py:242-247` `set_primary` / `set_private`.
- `"VN"` three times in `location` (`selectors.py:141`, `services.py:156`,
  `admin.py:83`, which raises a bare `StopIteration` if missing): one constant.
- PATCH bodies: `knowledge/api.py:56` uses the deprecated `payload.dict(...)`,
  `collection/api.py:69,109` a `model_fields_set` comprehension; use
  `model_dump(exclude_unset=True)` as the rest do.
- `collection/services.py:58`: "Mở khóa chế độ riêng tư (PIN) để đổi thứ tự mục." like
  the other refusals (collection.md updated).
- `portability/templatetags/portability.py:26`: sort the export boxes by
  `vietnamese_sort_key(title)`.
- `feed/adapters.py:62-63`: the 20 s timeout is per read; add an overall deadline in the
  chunked read. Loopback and LAN feed hosts stay allowed (feed.md → Known limit).
- Each small picture is decrypted twice (`media/admin.py:124`, `location/admin.py:275`
  via `picture_problem`).
- `portability/admin_views.py:176` uses `MAX_BYTES` as a row-number bound; `:61` names
  work columns in generic code.
- `knowledge/services.py:56-57`: an unknown key raises `InvalidNoteBody`.
- `location/services.py:65-93`: the error classes skip `super().__init__`.
- `pyproject.toml:120`: add `(chunk_sources)` beside `(search_sources) | (index_hooks)`;
  list `hide_guards` and `admin_filters`.
- `backend/tests/test_architecture.py:666-670`: add `"media": {"location"}`
  (architecture.md says the reverse is forbidden).
- `scripts/check.py:31`: widen coverage to every app's `selectors`, and
  `assistant/retrieval.py`, `assistant/lookups.py` (testing.md → privacy code); if that
  drops below 90 %, leave it and give the number. `:102-106`: `--only coverage-core`
  alone reads stale `.coverage` data.
