# Portability (`portability`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 3 slice 3 builds the
**export**; import (CSV/JSON templates, structured `.md`) comes in Phase 7.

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

## Deferred
- One ZIP with every module; CSV or JSON export; ids in the file (with import, Phase 7).
- Exporters for later modules: each registers its own when it is built.
- Import (Phase 7): preview → dedup → write, unknown frontmatter kept.

Decisions (owner, 2026-11-26): app label `portability`; one file per module (no ZIP
yet); the columns above with the review on one line, no ids, no episode list; order by
primary name in Vietnamese order; `include_private` refused in PUBLIC mode, a "Riêng
tư ✓" column and the `-all` file name in PRIVATE mode; a "Xuất dữ liệu" box on the
admin home page.
