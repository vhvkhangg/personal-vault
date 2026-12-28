# Portability (`portability`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 3 slice 3 builds the
**export**; Phase 7 slice 6 the CSV/JSON **import**, slice 7 the `.md` import and Ghi chú.

## Purpose
Give the owner a compact markdown file per module (stories, films, later people and the
rest) to paste into an AI chat or keep as a readable copy: one table, the main fields,
one row per entry (brief §6 → Export markdown cho AI).
Summaries written by an AI for one story or film (`portability/summaries/`) have their own page and rules: [work-parts.md](work-parts.md) → Summaries with an AI.

## NSFW
A normal export never holds an NSFW entry, with or without the PIN. The NSFW section has its own files (2026-12-23): only with the PIN, only NSFW
entries, for the kinds that can be NSFW: title "Truyện (NSFW)", file `fiction-nsfw.md`. Rules: [privacy.md](../privacy.md).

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

@dataclass(frozen=True)
class Exporter:
    module: str                   # "fiction", the URL key and file name
    title: str                    # "Truyện", the file heading
    columns: tuple[str, ...]      # Vietnamese column headings, the primary name first
    rows: RowSource               # rows(*, mode) -> Iterable[ExportRow]
    nsfw_rows: RowSource | None   # only the NSFW rows; None when the kind cannot be NSFW

def register(exporter: Exporter) -> None: ...   # another one for a module is refused
```

A module's `exports.py` builds its rows from its own selectors with the given `mode`
(so the visibility filter applies, trash excluded), and names, tags and counts through
the vault and module selectors with the same `mode`. `portability` only renders.

## What a file looks like
```markdown
# Truyện

Xuất lúc 2026-11-26 14:05 (giờ Việt Nam) · 3 mục

| Tên | Tên khác | Định dạng | Quốc gia | … |
|:---|:---|:---|:---|:---|
| Truyện thử | Test story | Truyện tranh | Hàn Quốc | … |
```
- UTF-8 (NFC), LF line ends. Sorted by primary name in Vietnamese order (as tags).
- A cell is one line: line breaks become spaces, `|` and `\` are escaped, spaces
  trimmed; an unset value is an empty cell. No ids (noise for an AI).
- No rows: the heading and the line "Không có mục nào.".

Columns:
- **Truyện** (`fiction.md`): Tên · Tên khác · Định dạng · Quốc gia · Ngôn ngữ gốc · Năm
  · Phát hành · Trạng thái (Muốn đọc…) · Tiến độ · Các lần đọc ([vault.md](vault.md) → Reading runs) · Số chương · Tác giả (the visible
  credits; other roles as "Tên (Họa sĩ)") · Tag · Điểm (1–10)
  · Yêu thích (★) · Nhận xét.
- **Phim** (`film.md`): Tên · Tên khác · Định dạng · Hình thức · Quốc gia · Ngôn ngữ gốc
  · Năm · Phát hành · Trạng thái (Muốn xem…) · Số tập (empty for
  none) · Đạo diễn · Diễn viên ("Tên (vai X)") · Người tham gia khác ("Tên (Biên
  kịch)") · Chuyển thể từ · Tag · Điểm · Yêu thích · Nhận xét. Not every episode.
- A person, source story or tag that is hidden (NSFW) is left out of the row that names it.

## Use cases
- `export_module(module, *, mode, only_nsfw, now, fetch_site) -> ExportFile` (file
  name and text; `fetch_site` is the request's `Sec-Fetch-Site`, with no default, see
  Privacy). An unknown module is "not found", and so is one that cannot be NSFW with `only_nsfw`. The normal
  file is read in PUBLIC mode, also when the PIN has been entered; the section's in `mode`.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/export` | The modules that can be exported: `module`, `title` |
| GET | `/api/export/{module}` | Download one file |

Under `/api/nsfw/export` the same two give the NSFW files.

The download answers `text/markdown; charset=utf-8` with
`Content-Disposition: attachment; filename="fiction.md"` and the usual
`Cache-Control: no-store`. The owner can open the link in the browser (logged in), and
the admin home page shows a "Xuất / nhập dữ liệu" box with one link per module, and with the PIN a second one, "Truyện (NSFW)",
for each kind that can be NSFW.

## Privacy notes
- Rows, names, tags and counts of a normal file all come from mode-aware selectors in PUBLIC mode, so an
  NSFW entry's names, tags and counts never reach it. A row of an NSFW file names people, tags and source stories of both kinds.
- The module name is the only thing in the URL; the file name never holds a title.
- Logs carry the module and the row count, never a cell.
- Only a request started in the app (a link here, or the address typed) is answered:
  another site's link is refused (`Sec-Fetch-Site`), so no page can drop a file with the
  owner's records into the download folder.
- The file is not rendered by the app, so no HTML sanitising here; the Reader and the UI
  sanitise when they show markdown (brief §12).
- Canary: probes for both endpoints, every module;
  the download must not contain the canary, and must be identical with and
  without the NSFW fixtures (differential check, ignoring the time line).

## Tests (written first)
Renderer (escaping `|`, `\`, line breaks; empty table; Vietnamese order); registry
(duplicate refused, unknown module → 404); fiction and film columns and values (labels,
countries, other names, tags, episode counts); an export leaves out NSFW entries (and
their names) and trashed entries, and is the same with the PIN; hypothesis property (an
export equals the export after hidden entries are deleted); `portability` imports no feature app (architecture
test); canary over both endpoints; admin box links.

## Import from CSV or JSON (Phase 7 slice 6)

Add many records at once from a JSON file or a spreadsheet (brief §6 → Import, §7):
upload → preview with errors and duplicates → write; nothing is written while any row
has an error. This slice covers **Truyện** and **Phim** (owner, 2026-12-15). The owner
has no file to move today (reading and film sites offer no export; entry is mostly by
hand), so the likely use is a list copied from a website into an AI chat, turned into
JSON with the columns below, and imported; a spreadsheet works the same way. Slice 7
adds `.md` files and Ghi chú.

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
   "Đã có", unticked) with "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện hay người mà file nhắc tới). Xem lại rồi bấm Nhập."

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
The export's columns, so an exported table can come back, plus "NSFW";
The number of episodes is not imported, and finished runs come in through a simpler column of their own. Only "Tên" is required. Empty means unset.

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
| Tiến độ (Truyện) | a place in the story ([work-parts.md](work-parts.md) → Progress) | Quyển 3 chương 2 |
| Lần đọc (Truyện) | finished runs separated by `;`: the end, or "bắt đầu → kết thúc" (`->` too), one side may be empty; dates as `2019`, `05/2019`, `12/05/2019` | 2019; 03/2024 → 05/2024 |
| Số chương (Truyện) | whole number 0–20 000 | 1200 |
| Tác giả (Truyện) | people separated by `;`; another role as "Tên (Họa sĩ)" or "Tên (Khác)" | Lâm Vân; Mộc Lan (Họa sĩ) |
| Đạo diễn (Phim) | people separated by `;` | Trần Minh |
| Diễn viên (Phim) | "Tên" or "Tên (vai Nhân vật)", separated by `;` | Lê Hà (vai Tiểu Vân) |
| Người tham gia khác (Phim) | "Tên (Biên kịch)" or "Tên (Khác)", separated by `;` | Đỗ An (Biên kịch) |
| Chuyển thể từ (Phim) | the name of one story already in the vault | Kiếm Mộng Giang Hồ |
| Tag | tags separated by `;` or `,`; "Nhóm: Tag" when the name is in two groups | Cổ Trang; Kết thúc: HE |
| Điểm | whole number 1–10 | 9 |
| Yêu thích, NSFW | yes: ✓, ★, x, có, 1, true · no: empty, không, 0, false | ✓ |
| Nhận xét | text; line breaks kept | Rất hay. |

Rules:
- A label (and yes/no) matches ignoring case and extra spaces; accents are required.
- Every name gets the language "Khác" (as a person typed on a work's page).
- NSFW ✓ marks the entry; otherwise it is a normal one.
- **People** (owner, 2026-12-15): a name matching (normalised, as dedup) exactly one live
  person is credited. No match: a new Người sáng tác is created with that name, NSFW
  when the row's entry is (as `credit_new_person`); later rows of the same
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
- Pressing "Nhập" checks the file again; if any row's status, matches or errors changed, or
  a name in the file now means another story or person (or an existing one instead of a new
  one, or the reverse; 2026-12-21), nothing is written (walk-through 4).

### Writing
- One transaction for the whole file: ticked rows in file order, each through its
  module's services (entry with names and work fields, then tags, credits, rating,
  favourite), so the sync outbox records every row. A service error on any row rolls
  everything back and shows the preview with that row's error.
- Creates only; existing entries are never changed (ids in files come later).

### Texts
Page (`<title>` "Nhập từ file"): heading "Nhập Truyện từ file" / "Nhập Phim từ file";
help and field label as in "Texts (markdown)" below (slice 7 widened them); buttons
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
| Changed meanwhile | "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện hay người mà file nhắc tới). Xem lại rồi bấm Nhập." |
| Waiting file gone | "Hết thời gian chờ (30 phút) hoặc file đã được nhập. Tải file lên lại." |
| NSFW row without the PIN | "Mục NSFW: nhập PIN để nhập."; above the table "File có {n} mục NSFW. Nhập PIN để nhập cả file." with the button "Nhập PIN" |
| Wrong extension | See "Texts (markdown)" (`.md` added) |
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
| Row: number | "{Cột}: cần là số nguyên từ {min} đến {max} (đang là “{v}”)." |
| Row: yes/no | "{Cột}: ghi ✓ nếu có, để trống nếu không (đang là “{v}”)." |
| Row: reference | "{Cột}: không tìm thấy “{v}” trong danh sách." |
| Row: Tiến độ | "Tiến độ: ghi như 15, 15.5, Ngoại truyện 2 hoặc Quyển 3 chương 2 (đang là “{v}”)." |
| Row: run | "{Cột}: không đọc được “{v}”. Ghi như 2019 hoặc 03/2024 → 05/2024, từ năm 1900 đến hôm nay." |
| Row: run reversed | "{Cột}: “{v}” có ngày bắt đầu sau ngày kết thúc." |
| Row: role | "{Cột}: vai trò “{r}” không dùng ở đây; dùng: {labels}." |
| Row: role missing (Người tham gia khác) | "{Cột}: ghi vai trò trong ngoặc, ví dụ “Đỗ An (Biên kịch)”; dùng: {labels}." |
| Row: character too long | "Diễn viên: tên vai tối đa 100 ký tự." |
| Row: same person and role twice | "{Cột}: " + the credits' duplicate message (`DUPLICATE_CREDIT_MESSAGE`) |
| Row: same name twice in the row | "{Cột}: " + the names' duplicate message (`DUPLICATE_NAME_MESSAGE`) |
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
  status, matches, errors; a fingerprint of all of them and of the tags found; a match marked NSFW meanwhile is left out); `services.run_import(module,
  *, mode, now, file_kind, data, chosen, fingerprint) -> ImportResult`.
- Admin pages, no API in this slice: `/admin/import/<module>/` (upload, preview, write,
  cancel) and `/admin/import/<module>/template.csv`. The file waits in the server-side
  session between preview and "Nhập" with its SHA-256, for 30 minutes at most, removed
  after writing, on "Hủy" and on a new upload.

### Privacy notes (import)
- Works without the PIN (owner, 2026-12-23). A row that says NSFW, or that could not be laid out, then shows only its
  row label (a Markdown file: "File {n}", since its name is the title) and its error. After "Nhập PIN" the same waiting file is previewed
  again with the PIN; nothing is uploaded twice. If the PIN ends before "Nhập", those rows are errors again and nothing is written.
- Without the PIN a normal row that matches an NSFW entry reads "Đã có" with "Đã có trong mục NSFW", or "Có thể trùng" with
  "Có thể trùng với một mục NSFW": no link or name. A person name that matches only an NSFW person counts as no match.
- The upload is a POST body; URLs carry the module name only; pages send `no-store`.
- Logs: module, file kind and counts; never a cell or the file name.
- The waiting file sits in the `django_session` row of the same database (no new place
  for data). It is usable for 30 minutes, removed after writing, on "Hủy" and on a new
  upload; an abandoned one stays until that session ends (logout or expiry, two weeks
  by default). Known limit, accepted: files are small in practice (an AI-made list is a
  few KB).

## Import from markdown files (Phase 7 slice 7)

Markdown notes, one file per record, the way Obsidian keeps them: a frontmatter block
(`Cột: giá trị` lines between `---`) and a body (brief §6 → Import: "frontmatter + các
mục", unknown frontmatter kept). Same page, preview, checks, ticks and writing as the
CSV/JSON import above; only the reading differs. This slice also adds **Ghi chú** to the
importers (owner, 2026-12-15), in every format (CSV, JSON and `.md`).

### How the owner uses it
1. **A folder of story notes.** The owner keeps reviews as Obsidian notes, for example
   `Kiếm Mộng Giang Hồ.md`:
   ```markdown
   ---
   Tác giả: Lâm Vân
   Trạng thái: Đã đọc
   Điểm: 9
   tags: [Cổ Trang, "Kết thúc: HE"]
   aliases: [剑梦江湖]
   bìa: https://example.com/kmgh.jpg
   ngày đọc: 2026-03-01
   ---
   # Kiếm Mộng Giang Hồ

   ## Nhận xét
   Mở đầu chậm, từ chương 40 rất cuốn.

   ## Trích dẫn
   > Kiếm ở trong lòng.
   ```
   Admin home → "Xuất / nhập dữ liệu" → Truyện → "Nhập từ file" → in the file picker,
   open the folder, Ctrl+A (the picker lists only `.csv`, `.json` and `.md` files), Open
   → "Xem trước". The table has one row per file, named by the file name, in file-name
   order; the summary reads "12 dòng mới · 1 đã có · 0 có thể trùng · 0 lỗi." "Nhập" →
   "Đã nhập 12 truyện, bỏ qua 1 dòng." The story has Tên "Kiếm Mộng Giang Hồ" (the `#`
   heading), Tên khác "剑梦江湖", Tác giả "Lâm Vân", Trạng thái, Điểm, both tags, and the
   Nhận xét:
   ```
   Mở đầu chậm, từ chương 40 rất cuốn.

   ## Trích dẫn
   > Kiếm ở trong lòng.

   Thông tin khác từ file:
   bìa: https://example.com/kmgh.jpg
   ngày đọc: 2026-03-01
   ```
2. **A broken file.** `Thanh Vân Kiếm.md` has `Điểm: 9.5` and the frontmatter line
   `Trạng thái Đã đọc` (no colon) on line 3. Its row shows "Frontmatter: lỗi cú pháp ở
   dòng 3 của file. Mỗi dòng ghi “Cột: giá trị”."; the other files are checked as usual.
   "Nhập" stays greyed out ("Sửa 1 lỗi trong file rồi tải lên lại. Chưa có dòng nào được
   ghi."). Once the colon is added, the next preview shows "Điểm: cần là số nguyên từ 1
   đến 10 (đang là “9.5”)."
3. **A folder of notes.** Admin home → "Xuất / nhập dữ liệu" → Ghi chú → "Nhập từ file", pick
   `Cách pha cà phê phin.md` (no frontmatter, no `#` heading) and `Đọc sách nhanh.md`:
   ```markdown
   ---
   tags: [Kỹ Năng]
   nguồn: https://example.com/doc-nhanh
   ---
   Đọc mục lục trước.
   ```
   "Đã nhập 2 ghi chú." The first note is titled "Cách pha cà phê phin" (the file name)
   with the whole file as Nội dung. The second is titled "Đọc sách nhanh", has the tag
   Kỹ Năng, and its Nội dung keeps the unknown key as a frontmatter block:
   ```markdown
   ---
   nguồn: https://example.com/doc-nhanh
   ---

   Đọc mục lục trước.
   ```

### Files
- `.md` files (extension, any case). Pick one or several at once (owner, 2026-12-15);
  several files must all be `.md`, a `.csv` or `.json` file is imported alone. At most
  1,000 files and 2 MB in all (the CSV/JSON limits).
- Each file is one row, labelled by its file name (table column "File"); rows are in
  file-name order (Vietnamese order, as the export). Text is UTF-8 (BOM allowed), NFC,
  LF line ends.
- **Frontmatter**: present only when the first line is `---`; it ends at the next line
  that is `---` or `...`. It is YAML, read without building objects (PyYAML's node
  tree): a value is text (quoted or not), a number, true/false, empty (`~`, `null` or
  nothing), or a list of those (`[a, b]` or `- a` lines). Values keep their written text:
  `9.5` stays "9.5", `2026-03-01` stays "2026-03-01". An empty frontmatter is allowed.
  A value with an explicit YAML tag other than the standard ones (`!!python/…`, `!x`)
  is the "Value shape" error under a column; under an unknown key it is kept as written.
  Nothing in the frontmatter ever runs.
- **Keys**: the module's column names, matched as CSV headings (ignoring case and extra
  spaces), plus Obsidian's own keys, which work in every format (CSV, JSON and `.md`):
  `title` = Tên, `aliases` = Tên khác, `tags` = Tag, and `Tiêu đề` = Tên for Ghi chú. A
  list works in a several-values column; a `;`-separated text works too (as in CSV); a
  list in a one-value column is the "Value shape" error.
- **Unknown keys** (`bìa`, `ngày đọc`, `cssclasses`…) are kept exactly as written (key,
  value and their lines), in file order (owner, 2026-12-15):
  - Truyện and Phim: at the end of Nhận xét, after a blank line, under the line
    "Thông tin khác từ file:" (walk-through 1);
  - Ghi chú: as a frontmatter block (`---` lines) at the top of Nội dung, then a blank
    line, then the body (walk-through 3); a note is markdown, so it stays a valid note.
  The text is checked after this (Nội dung's 200 000-character limit includes it).
- **Title**: Tên (or its key) from the frontmatter, when not empty; otherwise a `#` heading (one `#` and
  a space) that is the first non-blank line of the body; otherwise the file name without
  `.md`. That `#` line is left out of the body when it gave the title or equals the
  frontmatter's Tên (normalised as names); a different `#` heading stays in the body.
- **Body**: everything after the frontmatter and that `#` line is the long text (Nhận
  xét for Truyện and Phim, Nội dung for Ghi chú), blank space at both ends trimmed.
  Section headings stay as written, except a heading named as the long-text column
  (`## Nhận xét`, `## Nội dung`, any level) when it is the body's first non-blank line:
  it only labels the field, so it is left out.
- The long text may come from the frontmatter key or the body, not both.
- Unknown tags are row errors, as in CSV (tags are never created by an import).
- **The app's own export** (every module, normal or NSFW) is a table of many entries to
  read, not one entry: a file whose body has the
  export's summary line ("Xuất lúc … (giờ Việt Nam) · … mục · …", `render.py`) as a whole
  line is an error on that file's row (2026-12-21). The file name does not matter.
- A problem with one file (not UTF-8, frontmatter syntax, shape, repeated key, an export) is
  an error on that file's row; the other files are still checked.

### Ghi chú columns (every format)
| Column | Value | Example |
|:---|:---|:---|
| Tên (also `Tiêu đề`, `title`) | the note's title | Cách pha cà phê phin |
| Tên khác (`aliases`) | as for works | Pha phin |
| Tag (`tags`) | as for works | Ẩm Thực |
| Yêu thích | as for works | ✓ |
| Nội dung | markdown, line breaks kept, at most 200 000 characters | ## Dụng cụ |

No Điểm (notes have no rating in admin, `knowledge.md`). A note is never NSFW: a file whose
frontmatter marks it NSFW is an error on its row, never a normal note without a word. Dedup kind
`knowledge.note`; a matching title is "Đã có" and starts unticked, as for works (two
notes may still share a title when the owner ticks it). The template is
`notes-template.csv` (module key `notes`, as the export: `/admin/import/notes/`).

### Texts (markdown)
Page: field "File CSV hoặc JSON, hoặc các file .md"; help (every module) "Mỗi dòng (hoặc
mỗi mục JSON, mỗi file .md) là một {truyện / phim / ghi chú}. Chỉ cột Tên là bắt buộc.
Có thể chọn nhiều file .md cùng lúc, tối đa 1.000 file. File có lỗi thì chưa dòng nào
được ghi." After "Ví dụ JSON", a heading "Ví dụ file .md" shows a file built from the
module's column examples: frontmatter with the JSON example's columns other than Tên,
the Tên example as the `#` heading, the long-text example as the body. The "Các cột"
table shows each column's other keys, e.g. "Tên (hoặc title, Tiêu đề)". The admin box
gets a "Nhập từ file" link on the Ghi chú row. Success: "Đã nhập {n} ghi chú…".

| When | Message |
|:---|:---|
| Wrong extension | "Chỉ nhận file .csv, .json hoặc .md." |
| Several files, not all `.md` | "Chọn một file .csv hoặc .json, hoặc một hay nhiều file .md." |
| Too large (`.md`) | "Các file quá lớn: tối đa 2 MB và 1.000 file mỗi lần. Chia thành nhiều lần." |
| File: not UTF-8 | "File không phải UTF-8. Lưu lại file bằng UTF-8 rồi tải lên lại." |
| Frontmatter not closed | "Frontmatter: thiếu dòng --- đóng phần đầu file." |
| YAML syntax | "Frontmatter: lỗi cú pháp ở dòng {line} của file. Mỗi dòng ghi “Cột: giá trị”." ({line}: the file line of the bad key or of the unclosed quote) |
| Not key–value | "Frontmatter: mỗi dòng ghi “Cột: giá trị”." |
| Same key twice | "Frontmatter: “{key}” có hai lần." (a column and its Obsidian key count as one) |
| Value shape | "{Cột}: cần chữ, số hoặc danh sách chữ." (as JSON) |
| Long text in both places | "{Nhận xét / Nội dung}: ghi ở frontmatter hoặc phần thân file, không ghi cả hai." |
| NSFW in the frontmatter of a kind that cannot be | "NSFW: loại mục này không đánh dấu NSFW được. Bỏ dòng NSFW trong file nếu muốn nhập như mục thường." |
| Same name as another file | "Tên: trùng với file “{file}”." |
| The app's own export | "File này do app xuất ra để đọc (nhiều mục trong một bảng) nên không nhập lại được. Để thêm mục, dùng mỗi mục một file .md; để chuyển dữ liệu sang máy kia, dùng đồng bộ." |
| Nội dung too long | "Nội dung: dài quá 200 000 ký tự. Hãy tách thành nhiều ghi chú." |

The other row checks and messages are those of the CSV/JSON import. More than 1,000
files in one upload is refused by Django before the page runs ("Bad Request (400)");
known limit, accepted: the help states the limit and the file picker makes it rare.

### Privacy notes (markdown)
As the CSV/JSON import; the upload is a POST body and URLs carry the module name only. File names are
usually titles: they appear only on the admin page, never in logs or URLs. The waiting
upload (every file) sits in the session as in slice 6, with the same limits.

### Design (markdown)
- PyYAML (owner approved 2026-12-15; Phase 8's Reader needs it too), used only through
  `yaml.compose(…, Loader=yaml.SafeLoader)`: no object is built, so no YAML tag runs
  code, and an alias reuses its node instead of copying it.
- `markdown.py` (pure): reads an upload (`read_upload`, every format) and turns `.md`
  files into `RawFile` rows (frontmatter keys to columns, unknown
  keys kept, title and body rules, per-file problems).
- Uploads become `Upload(file_kind, files)` (each file a name and its bytes) for every
  format; the waiting upload in the session holds every file. Logs never carry a file
  name (it is usually a title).
- `entry_columns.py`: the columns shared by every entry (names, tags, Yêu thích); `work_columns.py` builds on it. `apps/knowledge/imports.py` registers the
  Ghi chú importer; it checks Nội dung with the notes service's own rule.

## Deferred
- One ZIP with every module; CSV or JSON export; ids in the file (update by id).
- Exporters for later modules: each registers its own when it is built.
- Import API and screen (Phase 9 UI); importers for other modules when the owner has a
  file for them; one `.md` file holding several records (JSON covers it).

Decisions (owner, 2026-11-26): app label `portability`; one file per module (no ZIP
yet); the columns above with the review on one line, no ids, no episode list; order by
primary name in Vietnamese order; a "Xuất dữ liệu" box on the
admin home page. An export never holds an NSFW entry (owner, 2026-12-22).
Import decisions (owner, 2026-12-15): Truyện and Phim only; unknown people become new
Người sáng tác; unknown tags are errors; Mới and Có thể trùng start ticked, Đã có not.
Markdown decisions (owner, 2026-12-15): Truyện, Phim and Ghi chú (Ghi chú in every
format); one file per record, several files picked at once; unknown keys at the end of
Nhận xét under "Thông tin khác từ file:" for works and as a frontmatter block at the top
of Nội dung for notes; PyYAML added.
