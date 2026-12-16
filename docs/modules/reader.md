# Reader (`reader`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 8 ([roadmap.md](../roadmap.md)
→ Phase 8). Requirements: [PROJECT-BRIEF.md](../PROJECT-BRIEF.md) §6.2 (Reader), §7
(Obsidian vault), §8 (RAG).

## Purpose
The owner writes a worldbuilding vault in Obsidian (Ideaverse). The app reads that
folder, never writes to it, and turns it into pages the owner can browse in the app
(Reader, slice 2) and ask questions about (`assistant`, slices 3–6). Reader and RAG use
**one parser**, so a RAG citation opens the right heading in the Reader.

Slice 1 builds the shared parser and the **index**: which pages the vault has, their
headings, frontmatter and links, and which links are broken. The owner uses it in admin
to re-read the vault and to find links to fix in Obsidian.

## Slice 1 — shared parser and vault index

### Default sensitivity
Ideaverse is PUBLIC (brief §6.1). Each source (vault folder) has one configured
sensitivity; a page takes its source's. A page whose source is not configured on this
machine is PRIVATE ([privacy.md](../privacy.md) → fail-closed). Derived rows (headings,
links) take their page's; a link is visible only if both of its pages are. Slice 1 has
no PUBLIC-mode read: everything is in admin, a PRIVATE-mode tool. The visibility
selectors come with the Reader (slice 2), which is their first PUBLIC-mode reader.

### Sources
- One source in this slice: **Ideaverse**, key `ideaverse`, folder from `IDEAVERSE_PATH`
  in `.env` (default `%USERPROFILE%\Downloads\Ideaverse`), sensitivity PUBLIC.
- Sources are configuration of this machine, not data: the path differs per machine and
  each machine has its own copy of the vault (a git repository). So the index is built
  on each machine and never synced (as feed's new articles, [feed.md](feed.md)).
- Settings: `IDEAVERSE_DIR` (`None` in `base` and `test`; `env.ideaverse_path()` in
  `dev` and `prod`). Tests point it at a temporary folder; no test reads the real vault.

### Which files are pages
As Obsidian shows them (owner, 2026-12-15):
- A **page** is a file ending in `.md` (case ignored) under the source folder, outside
  any folder or file whose name starts with `.` (`.obsidian`, `.agents`, `.git`,
  `.trash`). So `TEMPLATES/`, `DOCS/`, `SANDBOX/` and a root `AGENTS.md` are pages.
  Which pages RAG reads (only `CORE/`, with `IDEAS/` and `SANDBOX/` marked "chưa canon",
  brief §8) is decided in slice 3; the index keeps every page.
- Every other file outside `.git/` (`.base`, `.canvas`, images, files in hidden folders)
  is an **other file**: never a page, but a link to it is not broken.
- Symbolic links and junctions under the source folder are not followed (a link could
  leave the folder or loop); the configured folder itself may be one.
- Two files whose paths are equal after NFC (the same name typed with combining or
  precomposed accents): the first in path order is read, the other is ignored.
- Limits: more than 20,000 files (outside `.git/`) → the scan stops and changes nothing
  (the path is probably wrong); a page larger than 2 MB is kept in the list with a
  problem and no headings or links.

### Reading a page (shared parser, `shared/markdown/`)
Pure functions, no Django: `parse_page(text) -> ParsedPage`. The adapter decodes the
bytes (`utf-8-sig`; an error is the page's problem "Không phải UTF-8"), then the text is
NFC with LF line endings. markdown-it-py with the CommonMark preset plus tables and
strikethrough, raw HTML allowed (it is text for the index), and from mdit-py-plugins
`front_matter` and `dollarmath` (math is never read as links or emphasis). Inline math
follows Obsidian (Pandoc's rule): no space just inside the `$` and no digit right after
the closing `$`, so `giá $5 và [[Lam Phong]] $10` is text with a link.
`ParsedPage` holds:
- **frontmatter**: the YAML block at the top, as JSON values. Every scalar keeps its
  written text (`chapter: 3` → `"3"`, `date: 2026-01-02` → `"2026-01-02"`), `null`/`~`/
  empty → `null`, lists and maps kept. Read with `yaml.compose(…, Loader=SafeLoader)`,
  never `load`. Problems (the page keeps `{}` as frontmatter and is otherwise read):
  syntax error → "Frontmatter lỗi ở dòng {line}." ({line}: the file line); not
  key–value → "Frontmatter không phải dạng “khóa: giá trị”."; an anchor or alias (`&a`,
  `*a`) → "Frontmatter dùng &/* của YAML; app bỏ qua frontmatter này."
- **headings**: every heading, ATX and setext, in order: `order` (1, 2, …), `level`
  (1–6), `text` (plain text: formatting removed, a wikilink shown as its alias or
  target, inline code as its text) and `line` (1-based line in the file, frontmatter
  counted); a line break inside a heading is a space. Headings in code blocks, math and
  comments are not headings. Links write a heading's plain text (inline code without its
  backticks; verified on the vault 2026-12-15), so matching uses `text`.
- **links**, in order: `line`, `target` (as written, path or name, without `#…` or
  `|…`), `heading` (the part after the last `#`, or empty), `embed` (`![[…]]` or a
  markdown image), `markdown` (a markdown link, which resolves relative to its page).
  - Wikilinks `[[target]]`, `[[target|alias]]`, `[[target#heading]]`,
    `[[#heading]]` (this page), `[[target#h1#h2]]` (heading = `h2`), and embeds
    `![[…]]`. Inside a table, `[[target\|alias]]` (Obsidian's escaped pipe) reads the
    same as `[[target|alias]]`. A block reference `#^id` is a link to the page, with no
    heading.
  - Markdown links and images whose address has no scheme (`[x](Folder/Page.md)`,
    `[x](Page.md#Heading%20Text)`): the address is URL-decoded; `http:`, `https:`,
    `mailto:` and other schemes are not vault links.
  - Nothing inside code spans, code blocks, math or comments is a link.
- **comments** `%%…%%` (inline, or spanning lines) are removed before anything else, as
  in Obsidian's reading view: their headings and links do not exist. Waypoint's
  `%% Begin Waypoint %%` and `%% End Waypoint %%` are such comments; the list between
  them is ordinary text. A `%%` that is never closed hides the rest of the file, as in
  Obsidian (inference).
- **problems**: the messages above, in order.
- Inline tags (`#tag` in text) are not read: Ideaverse has none (verified 2026-12-15 on
  `CORE/`); frontmatter `tags` are kept in the frontmatter.

The parser also decides how a link's heading matches a page's heading:
`heading_key(text)` = NFC, casefold, each of `# | ^ : % [ ] \` replaced by a space,
whitespace collapsed, trimmed. Slice 2 renders HTML (nh3) from the same tokens and
gives heading *n* the anchor `h-n`: anchors carry no heading words, so a URL never shows
a title ([privacy.md](../privacy.md) → Browser-side rules).

### Resolving a link (Obsidian's rules)
For a link from page P (paths are relative to the source folder, `/`-separated; the
target's trailing `.md` and a leading `./` are dropped; comparisons use NFC + casefold):
1. Empty target (`[[#heading]]`) → P itself.
2. A markdown link's address is first taken relative to P's folder (`..` allowed, never
   above the source folder), then from the source folder.
3. A target with `/` matches the page whose path equals it, else the pages whose path
   ends with `/` + target.
4. A target without `/` matches the pages whose file name equals it.
5. One match → that page. Several → the one in P's folder if exactly one is there, else
   the shortest path, then the first in path order; the link is **ambiguous**.
6. No page matches, but an other file does (same rules, with its full file name, e.g.
   `Sơ Đồ.canvas`) → **other file**.
7. Nothing matches → **missing page**.
8. A resolved link with a heading whose `heading_key` equals no heading of the target
   page → **missing heading** (a block reference never checks).

Statuses (`LinkStatus`) and their labels: `ok` "Đúng", `ambiguous` "Nhiều trang cùng
tên", `missing_page` "Không có trang này", `missing_heading` "Trang có, heading không
có", `other_file` "Tệp không phải trang". "Hỏng" (broken) = `missing_page` and
`missing_heading`.

### Scanning
`scan_source(source, *, now)` reads the whole folder, then writes in one transaction:
- A new path → a new page (id UUIDv7); a known path → the same page, updated if its
  bytes changed (SHA-256), its headings and links replaced; a path gone → the page and
  its rows deleted. A renamed file is a new page. Ids stay stable while the path stays.
- Every link of the source is resolved again on every scan: a new page can fix a link in
  an unchanged page. A page whose bytes are unchanged but whose stored headings or links
  differ from a fresh parse (the parser changed) gets its rows replaced, without counting
  as changed.
- `position` orders pages by path in Vietnamese order (`vietnamese_sort_key` on each
  path segment), so `Đ…` sorts after `D…`, not after `Z…`.
- Counts in the message: new and removed pages, changed = known pages whose SHA-256
  changed; broken = `missing_page` + `missing_heading` links of the source; pages with
  a problem = pages whose `problems` is not empty.
- A page over 2 MB is not read (size from the file's stat): `sha256` empty, frontmatter
  `{}`, no headings or links, the problem text.
- Folder missing or not a folder → nothing changes, error message (Texts). A folder
  that cannot be listed during the scan (permission, removed) → nothing changes, error
  message (Texts). Too many files
  → nothing changes, error message. A page that cannot be read (locked, removed during
  the scan) keeps its old rows (a new one gets none) and gets the problem "Không đọc
  được file lúc quét."
- Logs: source key, counts and duration only; never a path, file name or heading (they
  are titles).
- Two scans at once run one after the other (SQLite `IMMEDIATE` transactions); the
  second simply finds the first's result.

### How the owner uses it (admin)
Names below are made-up; tests use a small made-up vault in a temporary folder.
1. **Quét lần đầu.** Admin → Vault Obsidian → Trang (empty: "Chưa quét vault. Bấm “Quét
   lại Ideaverse”."). Click **Quét lại Ideaverse** → "Ideaverse: 248 trang (248 mới, 0
   đổi, 0 bỏ đi). 12 liên kết hỏng, 2 trang có vấn đề." The list: Trang
   (`Lam Phong`), Thư mục (`CORE/Nhân Vật`), Heading 7, Liên kết ra 15, Liên kết tới 4,
   Vấn đề (empty, or the first problem), Sửa lần cuối (file time, `15/12/2026 09:30`),
   all on one page (up to 500), in Vietnamese path order. Ctrl+F finds a page: there is
   no search box, because admin search puts the words in the URL. Filter "Vấn đề"
   (Có / Không) shows the 2 pages with a problem.
2. **Sửa rồi quét lại.** In Obsidian the owner renames the heading "Quá khứ" of
   `Lam Phong` to "Thân thế" and adds `Thành Bạch Vân.md`. Quét lại → "Ideaverse: 249
   trang (1 mới, 1 đổi, 0 bỏ đi). 12 liên kết hỏng, 2 trang có vấn đề." A page that
   linked `[[Thành Bạch Vân]]` is fixed; `[[Lam Phong#Quá khứ]]` in another page is now
   "Trang có, heading không có". Nothing changed → "Ideaverse: 249 trang, không có gì
   thay đổi. 12 liên kết hỏng, 2 trang có vấn đề."
3. **Sửa liên kết hỏng.** Vault Obsidian → Liên kết opens on **Hỏng** (filter Trạng
   thái: Hỏng / Nhiều trang cùng tên / Tệp không phải trang / Đúng / Tất cả). Columns:
   Từ trang (`Hệ Thống Linh Văn`, links to the page), Dòng 42, Liên kết (`Lam
   Phong#Quá khứ`, `![[…]]`-embeds shown as `Lam Phong#Quá khứ (nhúng)`), Trạng thái,
   Tới trang (empty when missing). Order: from-page position, then line.
4. **Xem một trang.** Click `Lam Phong`: read-only. Đường dẫn
   `CORE/Nhân Vật/Lam Phong.md`, Nguồn Ideaverse, Sửa lần cuối, Cỡ `12,4 KB`,
   Frontmatter (as YAML-like lines `aliases: Tiểu Phong`), Vấn đề, then three tables:
   Heading (Cấp, Heading, Dòng), Liên kết ra (Dòng, Liên kết, Trạng thái, Tới trang),
   Liên kết tới (Từ trang, Dòng, Liên kết; the page's own `[[#…]]` links are not
   counted or listed). No add, change or delete anywhere: the vault
   is changed in Obsidian.
5. **Đường dẫn sai.** `IDEAVERSE_PATH` points to a folder that does not exist → Quét lại
   → error "Không thấy thư mục Ideaverse: C:\Users\…\Ideaverse. Sửa IDEAVERSE_PATH trong
   file .env rồi khởi động lại app." The old index stays.

### Models (local to each machine, not synced)
| Model | Fields | Notes |
|:-|:-|:-|
| `Page` | `id` UUIDv7; `source` (≤ 40, the source key); `path` (≤ 1 000, relative, `/`, NFC); `title` (file name without `.md`); `folder` (path of its folder, `""` at the root); `position` (int); `size` (bytes); `modified_at` (file time); `sha256` (64); `frontmatter` (JSON object); `problems` (JSON list of texts); `scanned_at` | Unique (`source`, `path`); index (`source`, `position`); `__str__` = id |
| `PageHeading` | `page` FK CASCADE; `order`, `level`, `text` (≤ 1 000), `line` | Unique (`page`, `order`) |
| `PageLink` | `page` FK CASCADE (from); `order`, `line`; `target` (≤ 1 000); `heading` (≤ 1 000, blank); `embed`; `markdown`; `status` (`LinkStatus`); `target_page` FK SET_NULL null; `target_heading` (int order, null) | Unique (`page`, `order`); index (`target_page`), (`status`) |

The three are `NOT_SYNCED` in `test_outbox_complete.py` ("built on each machine from its
own copy of the vault"). Backups copy them with the database; a restore is followed by a
re-scan when the owner next clicks Quét lại (stale rows are harmless: admin only).

### Texts
| Where | Text |
|:-|:-|
| App, models | "Vault Obsidian"; "trang" / "trang"; "liên kết" / "liên kết" |
| Button | "Quét lại Ideaverse" |
| Scan done | "Ideaverse: {n} trang ({new} mới, {changed} đổi, {removed} bỏ đi). {broken} liên kết hỏng, {problem_pages} trang có vấn đề." |
| Scan, nothing changed | "Ideaverse: {n} trang, không có gì thay đổi. {broken} liên kết hỏng, {problem_pages} trang có vấn đề." |
| Folder missing | "Không thấy thư mục Ideaverse: {path}. Sửa IDEAVERSE_PATH trong file .env rồi khởi động lại app." |
| Not configured (`IDEAVERSE_DIR` is `None`) | "Chưa đặt thư mục Ideaverse. Thêm IDEAVERSE_PATH vào file .env rồi khởi động lại app." |
| Folder cannot be listed | "Không đọc được thư mục Ideaverse lúc quét." |
| Too many files | "Thư mục {path} có hơn 20 000 file, chắc không phải vault Ideaverse. Kiểm tra IDEAVERSE_PATH trong file .env." |
| Empty list | "Chưa quét vault. Bấm “Quét lại Ideaverse”." |
| Page problems | "Không phải UTF-8"; "File lớn hơn 2 MB, app không đọc."; "Không đọc được file lúc quét."; frontmatter texts above |
| Help on the Trang list | "Trang là file .md trong vault, đọc từ thư mục trên máy này. Sửa trong Obsidian rồi bấm Quét lại; app không bao giờ ghi vào vault." |

Cỡ uses Django's `filesizeformat` ("12,4 KB" in Vietnamese).

### Design
- `backend/shared/markdown/` (pure, no Django): the markdown-it setup and our two
  inline rules (`# Pattern: Plugin` for wikilinks/embeds and comments, as mdit-py-plugins
  has neither, verified on Context7 2026-12-15), frontmatter reading, `heading_key`,
  `parse_page`. Reader and assistant both use it.
- `apps/reader/`: `sources.py` (the configured sources), `adapters.py` (`VaultFolder`
  Protocol: list files and read bytes without following links; the real one on
  `pathlib`), `resolve.py` (pure link resolution), `services.py` (`scan_source`),
  `admin.py`, `models.py`. No `api.py` and no selectors yet.
- Ask-first: markdown-it-py 4.3.0 and mdit-py-plugins 0.7.0 now, nh3 0.3.8 in slice 2
  ([tech-stack.md](../tech-stack.md)).

### Deferred
HTML, the tree, wikilink pages, callouts, math, mermaid, TOC, backlinks and hover in
the Reader (slice 2); scan on opening the Reader; RAG scope and chunks (slice 3);
`aliases` and `chapter` lookups (slice 4); more sources or per-folder sensitivity (when
the owner asks); inline tags.

Decisions (owner, 2026-12-15): add markdown-it-py, mdit-py-plugins (slice 1) and nh3
(slice 2); pages are every `.md` file outside hidden folders, as in Obsidian; one source,
Ideaverse, all PUBLIC (another vault or a private folder is a later slice); `%%`
comments are hidden and their links do not count.
