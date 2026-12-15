# Portability (`portability`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 3 slice 3 builds the
**export**; Phase 7 slice 6 the CSV/JSON **import**, slice 7 structured `.md`.

## Purpose
Give the owner a compact markdown file per module (stories, films, later people and the
rest) to paste into an AI chat or keep as a readable copy: one table, the main fields,
one row per entry (brief §6 → Export markdown cho AI).

## Default sensitivity
None of its own: an export is derived data and shows only what the request may see
([privacy.md](../privacy.md) → Derived data). PUBLIC entries only by default; PRIVATE ones
only when asked for, and only in PRIVATE mode.

## Models
None. Nothing is stored: a file is built on each request.

## Exporters registry (Registry pattern)
`portability` is a cross-cutting app and never imports a feature app
([architecture.md](../architecture.md) → Dependencies between apps). Each module registers
one exporter in its `AppConfig.ready()`:

```python
# apps/portability/exporters.py
@dataclass(frozen=True)
class ExportRow:
    cells: tuple[str, ...]        # one text per column
    private: bool                 # for the "Riêng tư" column

@dataclass(frozen=True)
class Exporter:
    module: str                   # "fiction", the URL key and file name
    title: str                    # "Truyện", the file heading
    columns: tuple[str, ...]      # Vietnamese column headings, the primary name first
    rows: RowSource               # rows(*, mode) -> Iterable[ExportRow]

def register(exporter: Exporter) -> None: ...   # another one for a module is refused
```

A module's `exports.py` builds its rows from its own selectors with the given `mode`
(so the visibility filter applies, trash excluded), and names, tags and counts through
the vault and module selectors with the same `mode`. `portability` only renders.

## What a file looks like
```markdown
# Truyện

Xuất lúc 2026-11-26 14:05 (giờ Việt Nam) · 3 mục · chỉ mục công khai

| Tên | Tên khác | Định dạng | Quốc gia | … |
|:---|:---|:---|:---|:---|
| Truyện thử | Test story | Truyện tranh | Hàn Quốc | … |
```
- UTF-8 (NFC), LF line ends. Sorted by primary name in Vietnamese order (as tags).
- A cell is one line: line breaks become spaces, `|` and `\` are escaped, spaces
  trimmed; an unset value is an empty cell. No ids (noise for an AI).
- No rows: the heading and the line "Không có mục nào.".
- With PRIVATE entries the line says "gồm cả mục riêng tư", a last column "Riêng tư"
  carries "✓" on PRIVATE rows, and the file is `<module>-all.md` instead of `<module>.md`.

Columns:
- **Truyện** (`fiction.md`): Tên · Tên khác · Định dạng · Quốc gia · Ngôn ngữ gốc · Năm
  · Phát hành · Trạng thái (Muốn đọc…) · Tiến độ · Số chương · Tác giả (the visible
  credits; other roles as "Tên (Họa sĩ)") · Tag · Điểm (1–10)
  · Yêu thích (★) · Nhận xét.
- **Phim** (`film.md`): Tên · Tên khác · Định dạng · Hình thức · Quốc gia · Ngôn ngữ gốc
  · Năm · Phát hành · Trạng thái (Muốn xem…) · Tiến độ · Tập ("đã xem 8/12", empty for
  none) · Đạo diễn · Diễn viên ("Tên (vai X)") · Người tham gia khác ("Tên (Biên
  kịch)") · Chuyển thể từ · Tag · Điểm · Yêu thích · Nhận xét. Not every episode.
- A row that names a non-PUBLIC person or source story is marked "Riêng tư" in a
  `-all` file, as an account naming a non-PUBLIC person is.

## Use cases
- `export_module(module, *, mode, include_private, now, fetch_site) -> ExportFile` (file
  name and text; `fetch_site` is the request's `Sec-Fetch-Site`, with no default, see
  Privacy). An unknown module is "not found". `include_private` in PUBLIC mode is refused
  with a fixed message (`IncludePrivateNeedsPrivateMode`); without it, rows are read in
  PUBLIC mode even when the request is PRIVATE.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/export` | The modules that can be exported: `module`, `title` |
| GET | `/api/export/{module}` | Download one file (query `include_private`, default false) |

The download answers `text/markdown; charset=utf-8` with
`Content-Disposition: attachment; filename="fiction.md"` and the usual
`Cache-Control: no-store`. The owner can open the link in the browser (logged in), and
the admin home page shows a "Xuất dữ liệu" box with both links per module.

## Privacy notes
- Rows, names, tags and counts all come from mode-aware selectors with the export's
  mode, so a PRIVATE entry's names, tags and counts never reach a PUBLIC export.
- The module name is the only thing in the URL; the file name never holds a title.
- Logs carry the module and the row count, never a cell.
- A `-all` file holds PRIVATE titles in plain text in the browser's download folder
  (Explorer preview and Windows Search can show it after the app locks); deleting it
  is the owner's choice (owner approved the download, 2026-11-26).
- Only a request started in the app (a link here, or the address typed) may include
  PRIVATE entries: another site's link is refused (`Sec-Fetch-Site`), so no page can drop
  a `-all` file into the download folder.
- The file is not rendered by the app, so no HTML sanitising here; the Reader and the UI
  sanitise when they show markdown (brief §12).
- Canary: probes for both endpoints, every module, with and without `include_private`;
  the PUBLIC-mode download must not contain the canary, and must be identical with and
  without the PRIVATE fixtures (differential check, ignoring the time line).

## Tests (written first)
Renderer (escaping `|`, `\`, line breaks; empty table; Vietnamese order); registry
(duplicate refused, unknown module → 404); fiction and film columns and values (labels,
countries, other names, tags, episode counts); PUBLIC export leaves out PRIVATE entries (and
their names) and trashed entries; `include_private` refused in PUBLIC mode, marked rows
and `-all` name in PRIVATE mode; hypothesis property (PUBLIC export equals the export
after hidden entries are deleted); `portability` imports no feature app (architecture
test); canary over both endpoints; admin box links.

## Import from CSV or JSON (Phase 7 slice 6)

Add many records at once from a JSON file or a spreadsheet (brief §6 → Import, §7):
upload → preview with errors and duplicates → write; nothing is written while any row
has an error. This slice covers **Truyện** and **Phim** (owner, 2026-12-15). The owner
has no file to move today (reading and film sites offer no export; entry is mostly by
hand), so the likely use is a list copied from a website into an AI chat, turned into
JSON with the columns below, and imported; a spreadsheet works the same way. Slice 7
adds structured `.md`.

### How the owner uses it
1. **A list made by an AI.** Admin home → "Xuất / nhập dữ liệu" → row Truyện → "Nhập
   từ file". The page shows the columns and a JSON example. The owner pastes the text of
   a followed-stories page into an AI chat, asks for "JSON theo các cột này", saves the
   answer as `truyen.json`, picks it and presses "Xem trước". The preview line reads "40
   dòng mới · 2 đã có · 1 có thể trùng · 0 lỗi." The 2 "Đã có" rows are unticked and
   name the existing story (a link to it); the "Có thể trùng" row is ticked and lists
   the similar names. The owner presses "Nhập" and sees "Đã nhập 41 truyện, bỏ qua 2
   dòng." with a link to the Truyện list. "Lâm Vân" (Tác giả), unknown before, is now a
   Người sáng tác credited on the stories that name it.
2. **A file with mistakes.** Mục 7 has Năm "20l5"; mục 12 has Định dạng "Manga"; mục 15
   has Tag "Võ Hiệp", which the vault does not have. The preview lists each under its row
   ("Năm: cần là số nguyên từ 1000 đến 2100 (đang là “20l5”).", "Định dạng: “Manga”
   không có trong danh sách: Truyện chữ, Truyện tranh, Khác.", "Tag: “Võ Hiệp” chưa có.
   Tạo tag trong admin (Tag, chọn nhóm) rồi tải file lên lại."), greys out "Nhập" and
   says "Sửa 3 lỗi trong file rồi tải lên lại. Chưa có dòng nào được ghi."
3. **A spreadsheet.** The owner downloads "Tải file mẫu CSV", fills it in Excel or Google
   Sheets and saves it as CSV. Excel's "CSV UTF-8 (Comma delimited)" (`,` or `;`) and
   Google Sheets' CSV work; Excel's plain "CSV" is refused with "File không phải UTF-8.
   Trong Excel chọn Lưu thành “CSV UTF-8 (Comma delimited)” rồi tải lên lại."
4. **Changed meanwhile.** Between "Xem trước" and "Nhập" the owner adds one of the stories
   by hand in another tab. "Nhập" writes nothing and shows the new preview (that row now
   "Đã có", unticked) with "Dữ liệu đã đổi từ lúc xem trước. Xem lại rồi bấm Nhập."

### Files
- `.csv` or `.json`, by extension. At most 2 MB and 1,000 rows (estimate of what one
  preview page shows well).
- UTF-8, with or without BOM; text becomes NFC.
- **CSV**: the first line holds the headings; the separator is `,`, `;` or tab, the one
  that splits the first line into known headings (`,` when none does). Quoted cells may
  hold separators and line breaks. Blank lines are skipped. A row is named by its row
  number in the spreadsheet (headings = row 1; a quoted line break stays in its row, a
  blank line counts as a row): "Dòng 7". "File CSV bị lỗi ở dòng {line}" keeps the
  physical line, since the reader stops there.
- A blank heading (an emptied column Excel still saves, `Tên,…,Nhận xét,`) is ignored
  when every cell under it is empty; a filled cell under it is the row error "Dòng có
  nhiều ô hơn số cột."
- **JSON**: an array of objects keyed by the headings. A value is a string, a number,
  true/false or null, or a list of strings in a several-values column. Rows are named
  from 1: "Mục 7".
- Headings and JSON keys match the column names ignoring case and extra spaces.
- The template is the heading line alone (every column, the table's order), UTF-8 with
  BOM so Excel shows Vietnamese: `fiction-template.csv`, `film-template.csv`. No example
  row (it could be imported by mistake); examples are on the page.

### Columns
The export's columns, so an exported table can come back, plus "NSFW" and "Riêng tư";
"Tập" (episodes) is not imported. Only "Tên" is required. Empty means unset.

| Column | Value | Example |
|:---|:---|:---|
| Tên | primary name | Kiếm Mộng Giang Hồ |
| Tên khác | names separated by `;` | 剑梦江湖; Sword Dream |
| Định dạng | Truyện: Truyện chữ, Truyện tranh, Khác · Phim: Phim lẻ, Phim bộ, Khác; empty means Khác | Truyện chữ |
| Hình thức (Phim) | Người đóng, Hoạt hình, Khác; empty means Khác | Hoạt hình |
| Quốc gia, Ngôn ngữ gốc | Vietnamese or English name, or code, from the reference list | Trung Quốc · CN |
| Năm | whole number 1000–2100 | 2015 |
| Phát hành | Sắp ra, Đang ra, Hoàn thành, Tạm ngưng, Ngừng hẳn | Hoàn thành |
| Trạng thái | Truyện: Muốn đọc, Đang đọc, Đã đọc, Tạm dừng, Bỏ dở · Phim: Muốn xem, Đang xem, Đã xem, Tạm dừng, Bỏ dở | Đã đọc |
| Tiến độ | text, at most 50 characters | Extra 2 |
| Số chương (Truyện) | whole number ≥ 0 | 1200 |
| Tác giả (Truyện) | people separated by `;`; another role as "Tên (Họa sĩ)" or "Tên (Khác)" | Lâm Vân; Mộc Lan (Họa sĩ) |
| Đạo diễn (Phim) | people separated by `;` | Trần Minh |
| Diễn viên (Phim) | "Tên" or "Tên (vai Nhân vật)", separated by `;` | Lê Hà (vai Tiểu Vân) |
| Người tham gia khác (Phim) | "Tên (Biên kịch)" or "Tên (Khác)", separated by `;` | Đỗ An (Biên kịch) |
| Chuyển thể từ (Phim) | the name of one story already in the vault | Kiếm Mộng Giang Hồ |
| Tag | tags separated by `;` or `,`; "Nhóm: Tag" when the name is in two groups | Cổ Trang; Kết thúc: HE |
| Điểm | whole number 1–10 | 9 |
| Yêu thích, NSFW, Riêng tư | yes: ✓, ★, x, có, 1, true · no: empty, không, 0, false | ✓ |
| Nhận xét | text; line breaks kept | Rất hay. |

Rules:
- A label (and yes/no) matches ignoring case and extra spaces; accents are required.
- Every name gets the language "Khác" (as a person typed on a work's page).
- NSFW ✓ makes the entry PRIVATE (as everywhere); Riêng tư ✓ sets the PRIVATE override;
  otherwise the module default (PUBLIC).
- **People** (owner, 2026-12-15): a name matching (normalised, as dedup) exactly one live
  person is credited. No match: a new Người sáng tác is created with that name, PRIVATE
  when the row's entry is not PUBLIC (as `credit_new_person`); later rows of the same
  file naming it reuse it. A name matching several live people is a row error.
- **Tags** (owner, 2026-12-15): a name (normalised, as tags) found in one group is used;
  "Nhóm: Tag" picks the group. Unknown tags are row errors, never created. A tag in
  several groups without "Nhóm:", or two tags of a single-choice group, are row errors.
- **Chuyển thể từ**: the live story whose name matches exactly (normalised); none or
  several is a row error.

### Preview
Every row is checked in full, in file order, before anything is shown. Status:
- **Lỗi**: one line per problem of the row (messages below). Any error greys out
  "Nhập".
- **Đã có**: a name of the row matches an entry of the same kind exactly (shared dedup;
  a trashed match is marked "(trong thùng rác)"). **Có thể trùng**: similar names only.
  **Mới**: neither.
- Ticked at the start (owner, 2026-12-15): Mới and Có thể trùng; Đã có unticked. The
  owner may change any tick; rows with errors have none.
- A matched entry shows its primary name linking to its admin page (UUID URL). A
  trashed match is plain text with "(trong thùng rác)": admin has no page for trashed
  entries (restore is in the trash API).
- Table: Dòng (or Mục) · Tên · Tình trạng · Nhập · Chi tiết (errors or matches), in file
  order, then "Nhập" and "Hủy".
- Pressing "Nhập" checks the file again; if any row's status, matches or errors changed,
  nothing is written (walk-through 4).

### Writing
- One transaction for the whole file: ticked rows in file order, each through its
  module's services (entry with names and work fields, then tags, credits, rating,
  favourite), so the sync outbox records every row. A service error on any row rolls
  everything back and shows the preview with that row's error.
- Creates only; existing entries are never changed (ids in files come later).

### Texts
Page (`<title>` "Nhập từ file"): heading "Nhập Truyện từ file" / "Nhập Phim từ file";
help "Mỗi dòng (hoặc mỗi mục JSON) là một truyện. Chỉ cột Tên là bắt buộc. File có lỗi
thì chưa dòng nào được ghi." ("một phim" for films); field "File CSV hoặc JSON"; buttons
"Xem trước", "Nhập", "Hủy"; link "Tải file mẫu CSV"; headings "Các cột" (columns Cột ·
Bắt buộc · Cách ghi · Ví dụ, filled from the table above) and "Ví dụ JSON"; the box on
the admin home becomes "Xuất / nhập dữ liệu" with a "Nhập từ file" link on the Truyện and
Phim rows.

| When | Message |
|:---|:---|
| Preview summary | "{n} dòng mới · {n} đã có · {n} có thể trùng · {n} lỗi." |
| Any error | "Sửa {n} lỗi trong file rồi tải lên lại. Chưa có dòng nào được ghi." |
| Written | "Đã nhập {n} truyện, bỏ qua {m} dòng." ("phim"; ", bỏ qua …" left out when 0) |
| Nothing ticked | "Chưa chọn dòng nào để nhập." |
| Hủy | "Đã hủy, chưa ghi gì." |
| Changed meanwhile | "Dữ liệu đã đổi từ lúc xem trước. Xem lại rồi bấm Nhập." |
| Waiting file gone | "Hết thời gian chờ (30 phút) hoặc file đã được nhập. Tải file lên lại." |
| PUBLIC mode (service) | "Mở khóa chế độ riêng tư (PIN) để nhập dữ liệu." |
| Wrong extension | "Chỉ nhận file .csv hoặc .json." |
| Too large | "File quá lớn: tối đa 2 MB và 1.000 dòng. Chia thành nhiều file." |
| Not UTF-8 | walk-through 3 |
| No rows | "File không có dòng nào để nhập." |
| Bad CSV | "File CSV bị lỗi ở dòng {line}." |
| Bad JSON | "File JSON bị lỗi ở dòng {line}." |
| JSON not a list of objects | "File JSON cần là một danh sách, mỗi mục có dạng {"Tên": "…"}." |
| Unknown heading | "Cột “{h}” không có trong mẫu {Truyện}. Các cột: {list}." |
| Repeated heading | "Cột “{h}” có hai lần." |
| No Tên column | "File cần có cột Tên." |
| Row: too many cells | "Dòng có nhiều ô hơn số cột." |
| Row: JSON value type | "{Cột}: cần chữ, số hoặc danh sách chữ." |
| Row: Tên empty | "Tên: không được để trống." |
| Row: bad name | "{Cột}: tên cần có chữ hoặc số, tối đa 500 ký tự." |
| Row: same name earlier | "Tên: trùng với dòng {n}." ("mục {n}" for JSON) |
| Row: label | "{Cột}: “{v}” không có trong danh sách: {labels}." |
| Row: number | "{Cột}: cần là số nguyên từ {min} đến {max} (đang là “{v}”)." (Số chương: "cần là số nguyên từ 0 trở lên (đang là “{v}”).") |
| Row: yes/no | "{Cột}: ghi ✓ nếu có, để trống nếu không (đang là “{v}”)." |
| Row: reference | "{Cột}: không tìm thấy “{v}” trong danh sách." |
| Row: Tiến độ | "Tiến độ: tối đa 50 ký tự." |
| Row: role | "{Cột}: vai trò “{r}” không dùng ở đây; dùng: {labels}." |
| Row: role missing (Người tham gia khác) | "{Cột}: ghi vai trò trong ngoặc, ví dụ “Đỗ An (Biên kịch)”; dùng: {labels}." |
| Row: character too long | "Diễn viên: tên vai tối đa 100 ký tự." |
| Row: same person and role twice | "{Cột}: " + the credits' duplicate message (`DUPLICATE_CREDIT_MESSAGE`) |
| Row: same name twice in the row | "{Cột}: " + the names' duplicate message (`DUPLICATE_NAME_MESSAGE`) |
| Row: Số chương too big | "Số chương: cần là số nguyên từ 0 đến 2147483647 (đang là “{v}”)." |
| Row: several people | "{Cột}: có {n} người tên “{v}”. Bỏ tên này khỏi file rồi gắn người sau khi nhập." |
| Row: unknown tag | "Tag: “{v}” chưa có. Tạo tag trong admin (Tag, chọn nhóm) rồi tải file lên lại." |
| Row: unknown group | "Tag: không có nhóm “{g}”." |
| Row: tag in groups | "Tag: “{v}” có ở nhiều nhóm ({groups}); ghi “Nhóm: {v}”." |
| Row: single choice | "Tag: nhóm “{g}” chỉ chọn một tag." |
| Row: no story | "Chuyển thể từ: không có truyện tên “{v}”." |
| Row: several stories | "Chuyển thể từ: có {n} truyện tên “{v}”. Để trống rồi gắn sau khi nhập." |

### Design
- **Importers registry** (Registry pattern, as exporters), `importers.py`:
  `Column(heading, required, several, how, example)`; `Importer(module, title, noun,
  kind, columns, check, write)` (`noun` "truyện"/"phim" for the texts, `kind` for
  dedup); `register(importer)`, `get(module)` (unknown → `UnknownModule`), `all()`.
  `check(cells, *, mode, context) -> CheckedRow(values, errors, names)` reads only;
  `write(values, *, mode, now, context) -> UUID` writes through the module's services.
  `context` holds the file's state across rows (names seen, people to create). Fiction
  and film register in `AppConfig.ready()` (`imports.py`). Both share the credit
  columns through `apps/people/imports.py` (`check_credits`, `write_credits`), the one
  module besides `services`/`selectors` another app may import from `people`
  ([architecture.md](../architecture.md) → Dependencies between apps).
- `work_columns.py`: the columns and checks shared by every work (all but Định dạng,
  Hình thức, Số chương and the people and source columns), through `vault` selectors.
- `parse.py` (pure): bytes → headings and rows (CSV/JSON rules), yes/no, whole numbers,
  labels, several-values split, "Tên (vai X)" / "Tên (Role)" split.
- `selectors.preview_import(module, *, mode, file_kind, data) -> Preview` (rows with
  status, matches, errors; a fingerprint of all of them); `services.run_import(module,
  *, mode, now, file_kind, data, chosen, fingerprint) -> ImportResult`.
- Admin pages, no API in this slice: `/admin/import/<module>/` (upload, preview, write,
  cancel) and `/admin/import/<module>/template.csv`. The file waits in the server-side
  session between preview and "Nhập" with its SHA-256, for 30 minutes at most, removed
  after writing, on "Hủy" and on a new upload.

### Privacy notes (import)
- Admin only, so PRIVATE mode only (the admin gate); the services refuse PUBLIC mode, so
  the preview may show every match. An API with PUBLIC-mode dedup comes with the UI.
- The upload is a POST body; URLs carry the module name only; pages send `no-store`.
- Logs: module, file kind and counts; never a cell or the file name.
- The waiting file sits in the `django_session` row of the same database (no new place
  for data). It is usable for 30 minutes, removed after writing, on "Hủy" and on a new
  upload; an abandoned one stays until that session ends (logout or expiry, two weeks
  by default). Known limit, accepted: files are small in practice (an AI-made list is a
  few KB).

## Deferred
- One ZIP with every module; CSV or JSON export; ids in the file (update by id).
- Exporters for later modules: each registers its own when it is built.
- Import API and screen (Phase 9 UI); importers for other modules when the owner has a
  file for them; structured `.md` (slice 7).

Decisions (owner, 2026-11-26): app label `portability`; one file per module (no ZIP
yet); the columns above with the review on one line, no ids, no episode list; order by
primary name in Vietnamese order; `include_private` refused in PUBLIC mode, a "Riêng
tư ✓" column and the `-all` file name in PRIVATE mode; a "Xuất dữ liệu" box on the
admin home page.
Import decisions (owner, 2026-12-15): Truyện and Phim only; unknown people become new
Người sáng tác; unknown tags are errors; Mới and Có thể trùng start ticked, Đã có not.
