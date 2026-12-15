# Plan 7.6 — Import from CSV or JSON (`portability`)

Spec: [modules/portability.md](../modules/portability.md) → Import from CSV or JSON.
Every rule, column, label and message is there; copy the texts exactly. Templates:
`apps/portability/exporters.py` (registry) and each module's `exports.py`;
`apps/finance/admin.py` `report_view` (an admin page with its own template);
`apps/sync/admin.py` (POST forms with CSRF in admin).

## Goal
In admin (PRIVATE mode) the owner uploads a `.csv` or `.json` file of stories or films,
sees a preview with every row's errors and duplicates, changes the ticks and writes the
ticked rows in one go; a file with any error writes nothing.

## Approved ask-first items (owner, 2026-12-15)
- None needed: no dependency (stdlib `csv`, `json`, `hashlib`), no model, no migration,
  no sync format change. If the work seems to need one, stop and report.
- Owner decisions for the behaviour: spec → "Import decisions".

## Settled with this plan
- **`parse.py`** (pure, no Django): `read_file(data: bytes, *, file_kind: FileKind) ->
  RawFile(headings, rows)` where `FileKind(StrEnum)` is `csv`/`json` and a row is
  `RawRow(number, cells: dict[str, str | list[str] | None])` (JSON numbers and booleans
  become text: `true` → "true"); `FileError(message)` for file-level refusals. Limits as
  constants `MAX_BYTES = 2 * 1024 * 1024`, `MAX_ROWS = 1000`. UTF-8 via
  `data.decode("utf-8-sig")` (`UnicodeDecodeError` → the Not UTF-8 text), then NFC. CSV:
  separator chosen on the first line among `,`, `;`, `\t` by most known headings
  (`headings` passed in), `csv.reader(strict=True)` (`csv.Error` → "File CSV bị lỗi ở
  dòng {reader.line_num}."); numbers are the physical line of the row's start. JSON:
  `json.JSONDecodeError.lineno`. Heading matching: casefold + collapsed spaces. Helpers:
  `split_several(text, seps)`, `parse_yes_no`, `parse_int(text, *, low, high)`,
  `match_label(text, labels)`, `split_credit(text) -> (name, inside | None)` (last
  "(…)" group; "vai X" in it is the character).
- **`importers.py`**: `Column`, `CheckedRow`, `Importer`, `ImportContext` (names seen →
  row label; new people planned, keyed by normalised name), registry `IMPORTERS` with
  `register`/`get`/`all` (same duplicate rule as exporters). `RowError(column, message)`.
- **`work_columns.py`**: `WORK_COLUMNS` (Tên, Tên khác, Quốc gia, Ngôn ngữ gốc, Năm,
  Phát hành, Trạng thái, Tiến độ, Tag, Điểm, Yêu thích, NSFW, Riêng tư, Nhận xét) and
  `check_work_cells(cells, *, mode, status_labels, context) -> (WorkValues, errors)`;
  `write_work_extras(entry_id, values, *, mode, now)` (tags via `set_entry_tags`, then
  `set_rating`, `set_favorite`). Module checks add their own columns; the column order
  of the template and the guide is the spec table's.
- **vault selectors** (new, mode-aware, exported from `apps.vault.selectors`):
  `find_reference(kind, text, *, mode) -> ReferenceItem | None` (`name_vi`, `name_en` or
  `code`, casefold); `find_tags(text, *, mode) -> list[Tag]` (normalised, with group);
  `find_live_entries(text, *, kind, mode) -> list[Entry]` (exact normalised name, not
  trashed). People and "Chuyển thể từ" use the last one (`people.person`,
  `fiction.fiction`).
- **`apps/fiction/imports.py`, `apps/film/imports.py`**: `IMPORTER` each (module
  `fiction`/`film`, titles "Truyện"/"Phim", nouns "truyện"/"phim"), registered in
  `AppConfig.ready()` beside the exporter. `write` calls `create_fiction`/`create_film`
  with `NewName(text, NameLanguage.OTHER)` (primary first), then `write_work_extras`,
  then credits in cell order: an existing person → `people.services.add_credit`; a new
  name → `credit_new_person` the first time, `add_credit` with that person afterwards
  (kept in the context). Role labels from `people.selectors.ROLE_LABELS` limited to
  `CREDIT_ROLES[kind]`; "Tác giả" cell without "(…)" → author, "Đạo diễn" → director,
  "Diễn viên" → actor (inside "vai X" → character), "Người tham gia khác" needs a role.
- **`selectors.py`**: `ImportNeedsPrivateMode(VaultError)` (spec text);
  `preview_import(module, *, mode, file_kind, data) -> Preview` (`rows: list[
  PreviewRow(number, label, name, status, ticked, matches, errors)]`, counts,
  `fingerprint` = SHA-256 of the file hash plus each row's status, match ids and error
  texts). Dedup through `find_duplicates(name, mode=mode, kind=importer.kind)` for every
  name of the row. `RowStatus(StrEnum)`: `new`, `exists`, `similar`, `error`.
- **`services.py`**: `run_import(module, *, mode, now, file_kind, data, chosen,
  fingerprint) -> ImportResult(written, skipped)`; re-runs `preview_import`, raises
  `PreviewChanged(preview)` on another fingerprint, `NothingChosen`, then
  `transaction.atomic()` writing the chosen error-free rows in order; a `VaultError` on
  a row becomes `RowWriteFailed(preview)` with that row's error added. Log module,
  file kind and counts only.
- **`admin_views.py`** + `admin_urls.py` mounted in `config/urls.py` as
  `path("admin/import/", include(...))` before `admin.site.urls`, each view wrapped in
  `admin.site.admin_view`: `import_view(request, module)` (GET page; POST `action` =
  `preview` | `import` | `cancel`) and `template_view(request, module)` (CSV attachment,
  `﻿` + headings, `text/csv; charset=utf-8`). Session key `portability_import` =
  `{module, file_kind, text_b64, sha256, at}`; older than 30 minutes or another module →
  the Waiting file gone text. Templates `portability/import.html` extending
  `admin/base_site.html`. Unknown module → `Http404`.
- **Admin home box** (`templatetags/portability.py`, `export_box.html`): caption "Xuất /
  nhập dữ liệu", a "Nhập từ file" cell on rows whose module has an importer.
- **Elsewhere**: import-linter portability layers → `["(api) | (templatetags) |
  (admin_views) | (admin_urls)", "services", "selectors", "(exporters) |
  (work_columns)", "importers", "(render) | (parse)"]`; `test_outbox_complete.py`
  (`run_import` in the scripted run); `test_owner_text.py` picks up the new
  `public_message`s.

## Tests first (one line per rule)
- parse: BOM and no BOM; non-UTF-8 refused; NFC; `,` `;` tab detected; quoted separator
  and line break; blank lines skipped; line numbers after a multi-line cell; strict CSV
  error line; JSON syntax line; JSON not a list / item not an object; JSON value types;
  too many cells; too large by bytes and by rows; no rows; heading casefold; unknown,
  repeated and missing Tên headings with the exact texts.
- cell helpers: yes/no sets; whole-number ranges and texts (Năm, Điểm, Số chương);
  label match ignoring case and spaces, accents required; several-values split for
  names (`;`) and tags (`;` and `,`); credit split with role, "vai X", none.
- work columns: reference by name_vi, name_en, code, unknown; Tiến độ > 50; NSFW and
  Riêng tư → effective PRIVATE; status labels per module; tags (one group, "Nhóm: Tag",
  unknown tag, unknown group, in two groups, single choice); empty Định dạng/Hình thức →
  Khác.
- people: one match credited; several → error; none → one new Người sáng tác reused by
  later rows; PRIVATE when its first row is not PUBLIC; wrong role for the kind;
  "Diễn viên" character.
- Chuyển thể từ: one story linked; none; several; a trashed story does not match.
- preview: statuses new/exists (trashed marked)/similar/error; ticks at the start;
  same name earlier in the file (primary or other name) with the "dòng"/"mục" texts;
  summary counts; fingerprint stable for the same file and DB, changes after a match is
  added; PUBLIC mode refused.
- run_import: writes ticked rows only, in order, with names, fields, tags, credits,
  rating, favourite and outbox rows; any error → nothing written; changed fingerprint →
  nothing written and the new preview; a service error on row N rolls back rows before
  it; nothing chosen; result texts with and without skipped rows.
- admin: walk-throughs 1–4 through the client (upload, preview table and texts, ticks,
  write, cancel, expired session, other module in session, template download bytes and
  name); the home box caption and links; PUBLIC mode → the PIN page for both URLs; no
  name in any URL; no cell or file name in logs (caplog).
- architecture: `portability` still imports no feature app.

## Risks
- Re-running the preview on "Nhập" doubles the dedup work (≤ 1,000 rows; estimate a few
  seconds at most).
- The waiting file in the session row: removed on write/cancel/new upload, stale after
  30 minutes; a session never revisited keeps it until Django's session cleanup.

## What the owner can use
"Nhập từ file" for Truyện and Phim on the admin home, with the CSV template.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md` and the diagrams when closing.

## Review
Round 1 (Claude, 2026-12-15) on `a330a6d`. The spec was updated with the decisions
below (Files, Preview, Texts, Design); copy its texts exactly.

**Important**
1. `admin_views.py:181-201`, `admin_urls.py:16-20`, `import_trash.html`,
   `import.html:50`, `test_canary.py:146-177`: the trashed-match page is not in the
   spec, shows only the name and adds an admin URL serving PRIVATE names. Fix: show a
   trashed match as plain text "{name} (trong thùng rác)" (spec → Preview); delete the
   view, URL, template and its canary test.
2. `parse.py:80,87`, `test_parse.py:30-36`: CSV rows are numbered by physical line; the
   spec names the spreadsheet row. Scenario: a Nhận xét with a line break on row 2 makes
   every later "Dòng N" one too high. Fix: number = records read + 1, blank records
   counted (headings = 1); keep `reader.line_num` only for "File CSV bị lỗi ở dòng
   {line}"; update the test (rows 2 and 4 in that example).
3. `parse.py:79`, `selectors.py:172-176`: a trailing empty heading (`Tên,…,Nhận xét,`
   from an emptied Excel column) refuses the file as `Cột “” không có…`. Fix (spec →
   Files): ignore blank headings and their empty cells; a filled cell under one is the
   row error "Dòng có nhiều ô hơn số cột."; tests for both.
4. `test_parse.py`: the plan's "parse: … NFC" test is missing. Fix: one CSV case with
   NFD text in a heading and a cell, one JSON case with a `́` escape, both asserting
   NFC.
5. `people/imports.py:46-52,105`: two owner texts are unclear. "Người tham gia khác"
   without "(…)" gives `vai trò “” không dùng ở đây`; a character over 100 characters
   gives `InvalidCredit`'s text about "thứ tự từ 1 trở lên". Fix: the spec's "Row: role
   missing" and "Row: character too long" texts; tests for both.

**Nits** (fix if cheap)
- `admin_views.py:88,133`: catch `ImportNeedsPrivateMode` and show its message.
- `pyproject.toml:116`: add `(imports)` beside `(exports)` in the app-layers contract.
- `test_import.py:330-336`: assert the PRIVATE row is hidden (`find_live_entries(...,
  mode=PUBLIC) == []`) and the new person is `PersonRole.CREATOR`.
- Walk-through 3 (not UTF-8) through the admin client.
- `test_import.py:383`: register a test importer whose `write` fails on row N instead of
  monkeypatching `create_fiction` (`testing.md`).
- `work_columns.py:46,53` `WORK_COLUMNS[:2]` → `NAME_COLUMNS`; `admin_views.py:129` a
  plain `int()` with a range check; `selectors.py:151` and `:249` one label helper.
- `reference.py:51`: `find_reference` reads the whole list per cell; look each list up
  once per preview (the context or a small dict).

Accepted, no change: `apps/people/imports.py` as a cross-app module (now in the spec's
Design and `architecture.md`); the waiting file kept until the session ends (spec →
Privacy notes, known limit).
