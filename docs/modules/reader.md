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
the Reader (slice 2); scan on opening
the Reader;
`aliases` and `chapter` lookups (slice 4); more sources or per-folder sensitivity (when
the owner asks); inline tags.

Decisions (owner, 2026-12-15): add markdown-it-py, mdit-py-plugins (slice 1) and nh3
(slice 2); pages are every `.md` file outside hidden folders, as in Obsidian; one source,
Ideaverse, all PUBLIC (another vault or a private folder is a later slice); `%%`
comments are hidden and their links do not count.

## Slice 2 — Reader pages

### What the owner gets
A reading view of the vault: a folder tree, each page as Obsidian's reading view shows
it (wikilinks, callouts, tables, raw HTML, math and mermaid as code), its table of
contents, the pages that link to it, and a preview of a linked page on hover. Read-only:
the vault is changed in Obsidian. Until the app window (Phase 9) it lives in admin, so
it needs the PIN like the rest of admin (owner, 2026-12-16). The same data is served by
the API for Phase 9.
Search moves to slice 3: it uses the chunk index that slice builds, so a result opens
the page at its heading and there is one text index, not two (Claude, 2026-12-16).

### Privacy (`selectors.py`, the first PUBLIC-mode reader)
- A page's sensitivity is its source's (`sources.sensitivity_of(key)`); a key that is
  not a configured source → PRIVATE. Ideaverse is PUBLIC (slice 1).
- `visible_pages(*, mode)`: PRIVATE → every page; PUBLIC → pages of PUBLIC sources.
  Every read in this slice starts from it: tree, detail, headings (rows of a visible
  page), backlinks. Pages are not entries and `reader` imports no other app
  (`test_architecture.py` → cross-cutting apps), so this is reader's own filter on the
  same rule (unknown sensitivity → PRIVATE).
- Links never cross sources (resolution is per source), so a page's stored HTML links
  only to pages of the same sensitivity. Backlinks still come only from visible pages
  (derived-data rule), counted after filtering.
- A hidden or unknown page id → 404 with the API's fixed not-found body.
- URLs carry the page id only; the read views' `<title>` is "Đọc vault", never a page
  title ([privacy.md](../privacy.md) → Browser-side rules).
- Canary: PRIVATE pages (an unconfigured source key, `CANARY-PRIVATE` in title, folder,
  HTML, frontmatter and headings), a link between two of them, and a PRIVATE page's
  link row to the PUBLIC page made directly in the factory (as a later cross-source
  link would be): PUBLIC answers never show or count any of them.

### Rendering (`shared/markdown/render.py`, pure)
`render_page(text, *, page_id, links) -> str` parses with the same markdown-it setup as
`parse_page` and numbers links the same way (one shared walk), so link *n* of the HTML
is `PageLink` order *n*. `links` holds one `RenderLink(state, page_id, heading)` per link
(`LinkState`: `resolved` for `ok` and `ambiguous`, `missing_heading`, `missing_page`,
`other_file`); a count that differs from the page's links raises `ValueError`.

| Markdown | HTML |
|:-|:-|
| heading *n* (order in the page) | `<hN id="h-n">` |
| wikilink or vault markdown link, resolved | `<a class="internal-link" href="{id}#h-{k}">`; `href="{id}"` with no heading; `href="#h-{k}"` when it targets this page |
| … heading missing | `<a class="internal-link missing-heading" href="{id}" title="Trang có, heading không có">` |
| … page missing | `<span class="missing-link" title="Không có trang này">` (no link) |
| … an other file | `<span class="file-link" title="Tệp không phải trang; mở trong Obsidian để xem.">` |
| `![[page]]` | the same link with class `embed-link` (no transclusion: Ideaverse has none) |
| `![[file]]` of an other file, vault markdown image | `<span class="file-embed">Tệp {target}: mở trong Obsidian để xem.</span>` |
| image whose address has a scheme (`https:`, `data:`) | `<span class="remote-image" title="Ảnh ngoài vault, app không tải.">{alt}</span>` |
| link `http:`, `https:`, `mailto:` | `<a class="external-link" href="…" target="_blank" rel="noopener noreferrer">` |
| link with another scheme (`obsidian:`, `file:`, `javascript:`) | its text, no link |
| callout | below |
| `$…$`, `$$…$$` | `<span class="math math-inline">` / `<div class="math math-block">`, the TeX as escaped text; `$$…$$` inside a line of text is `<span class="math math-block">` shown as a block by CSS (a `div` would split the paragraph; Claude, 2026-12-16) |
| ```` ```mermaid ```` | `<pre class="mermaid">`, the source as escaped text |
| other fences | `<pre><code class="language-{info}">` (info lowercased, only `a-z0-9_+-`, else no class) |
| table | markdown-it's, alignment as `style="text-align:…"` |
| raw HTML | through the allow-list below |
| frontmatter, `%%` comments | not in the HTML |

Link text: the alias; else `target > heading` (`Lam Phong > Thân thế`); else the target
or, for `[[#heading]]`, the heading (inference: Obsidian's reading view). A markdown
link keeps its own text. Math and mermaid show as code until Phase 9 draws them
(KaTeX, mermaid; owner, 2026-12-16).

**Callouts** (as Obsidian): a blockquote whose first line starts with `[!type]`, then
optional `+` or `-`, then an optional title; the type is case-insensitive. Nested
callouts work at any depth; a blockquote without the marker stays `<blockquote>`.
- No fold: `<div class="callout" data-callout="{type}"><div class="callout-title">…</div><div class="callout-content">…</div></div>`.
- `-`: `<details class="callout" data-callout="{type}"><summary class="callout-title">…</summary><div class="callout-content">…</div></details>`, closed; `+`: the same with `open`.
- `{type}` lowercased; anything but `a-z0-9-` or longer than 40 → `note`.
- Title: the text after the marker (inline markdown, links count as links); none →
  the type with its first letter capitalised, as Obsidian (`[!warning]` → "Warning",
  `[!faq]` → "Faq", inference; owner, 2026-12-16).
- Colours by Obsidian's groups: `note` and `info` blue; `abstract` `summary` `tldr`
  cyan; `tip` `hint` `important` teal; `success` `check` `done` green; `question` `help`
  `faq` and `warning` `caution` `attention` orange; `failure` `fail` `missing` `danger`
  `error` `bug` red; `example` purple; `quote` `cite` grey; any other type (`calculator`)
  as `note`.

**Allow-list** (`shared/markdown/sanitize.py`, nh3, applied once to the whole rendered
page; Ideaverse's raw HTML is `div`, `span`, `b`, `br`, `th`, `s` with inline `style`,
counted 2026-12-16):
- Tags: `a b blockquote br code del details div em h1–h6 hr i kbd li mark ol p pre s
  span strong sub summary sup table tbody td th thead tr u ul`. Everything else (`img`,
  `iframe`, `script`, `style`, forms) is removed; its text stays where nh3 keeps it.
- Attributes: `href title target class` on `a`; `start` on `ol`, digits only (a list
  that resumes at `3.` keeps its numbers; Claude, 2026-12-16); `id` on headings, only
  `h-<digits>`;
  `class style title` on `div span b i p pre code td th summary`; `data-callout` on
  `div details`, only `a-z0-9-`; `open` on `details`; `target` only `_blank`.
- `class` keeps only the names in the table above (`language-*` on `code`).
- `style` keeps only `color background-color font-weight font-style text-decoration
  text-align letter-spacing text-shadow padding margin border border-radius display
  flex flex-direction flex-wrap gap justify-content align-items` (no `position`, no
  `background`, so no `url(…)` and no overlay).
- URL schemes `http https mailto`, and relative addresses (internal links).
- HTML comments removed; `rel="noopener noreferrer"` on every link.

### Storing (scan)
- `Page.html` (text, null): the sanitised HTML. `null` = not rendered since this slice
  was installed; `""` = an empty page, or a page not read (over 2 MB, not UTF-8).
- Every scan renders every page it read, after links are resolved (a new page changes
  how other pages' links render), and writes `html` only where it differs. A page that
  cannot be read keeps its old HTML. HTML changes do not count as "đổi" in the message.
- Cost (estimate): 250 pages render in well under a second.

### Read views (admin, `apps/reader/admin.py`)
- `admin/reader/page/read/` (start) and `admin/reader/page/read/<id>` (a page). The page
  id is the last part of the URL, so the relative hrefs above work here and in Phase 9.
- Admin's own left menu is hidden on these views, so the page gets the room (Claude,
  2026-12-16).
- Layout: tree (left, ~260 px), the page (middle, max ~760 px), Mục lục and Liên kết tới
  trang này (right, ~260 px); under ~1 000 px wide they stack: tree, page, side.
- Tree: per source, folders as `<details>` (closed, except the folders of the open
  page), in each folder its subfolders first (Vietnamese order of the name), then its
  pages (by `position`); the open page bold (`aria-current="page"`).
- Page: Nguồn / folder path as text (`Ideaverse / CORE / Nhân Vật`), the title (file
  name), "Sửa lần cuối {dd/mm/yyyy HH:MM}", Thuộc tính (the frontmatter, `key: value`,
  lists joined by ", ") when there is any, problems in a note when there are any, then
  the HTML. Only `html` is output unescaped, because it is `render_page`'s sanitised
  result; every other field is escaped.
- Mục lục: every heading, indented by level, linking `#h-n`; hidden when the page has
  none. Liên kết tới trang này: one line per visible page linking here (its own
  `[[#…]]` links not counted), title linking to its read view, "({n} lần)" when n > 1,
  in `position` order; none → the empty text.
- Buttons: "Quét lại Ideaverse" (POSTs to the slice 1 scan with `page` = this id, then
  comes back to this page; from the start, or with a `page` that is not a UUID, back to
  the start), "Danh sách trang" (the list), then "Hỏi trợ lý" (the ask page) and "Chỉ
  mục tìm kiếm" (the search page without a query: counts, status, "Tính vector" and
  "Cập nhật chỉ mục"; Phase 8 review).
  Slice 1's list gets "Đọc Ideaverse" (object tool) and a column "Đọc" per row; the
  detail gets "Đọc trang này".

### Hover preview (`reader/static/reader/preview.js`)
- On an `internal-link` in the page's HTML, after the pointer rests 400 ms or the link
  gets keyboard focus: `GET /api/reader/pages/{id}` (cached while the page is open),
  then a box under the link: the title in bold and the page's HTML, at most 420 × 320
  px, scrolling, scrolled to `h-k` when the link has one. Ids inside the box become
  `p-h-k`, so the page's own anchors stay unique.
- It closes 300 ms after the pointer leaves both the link and the box, on Esc and on
  blur. Links in the box work by click; they open no second box. A non-200 answer shows
  no box; a page whose `html` is `null` or `""` shows only its title. Its requests are
  passive (they never extend the PRIVATE timer), and a cached page is reused only after
  `/api/privacy/status` still answers PRIVATE; otherwise the cache is cleared (settled
  in the build, 2026-12-16). Missing links and file links have only their `title` tooltip.

### API (`reader_router`, mounted at `/api/reader`)
| Method | Path | Answer |
|:-|:-|:-|
| GET | `/api/reader/tree` | `{sources: [{key, label, folders: [Folder], pages: [PageRef]}]}`; `Folder` = `{name, folders, pages}`, `PageRef` = `{id, title}`; order as the tree above; sources with no visible page left out |
| GET | `/api/reader/pages/{page_id}` | `{id, source, source_label, title, folder, modified_at, frontmatter, problems, html, headings: [{order, level, text, anchor}], backlinks: [{page_id, title, folder, count}]}`; `anchor` = `h-{order}` |

Schemas are named `ReaderSourceOut`, `ReaderFolderOut`, `ReaderPageRefOut`, `PageOut`:
ninja keys OpenAPI components by class name, and `backend/tests/test_api.py` fails on
two different schemas with one name (review 2026-12-16). The tree answers whole: a tree cannot be cut into pages, and the scan caps a source at
20 000 files. Backlinks answer whole (a record's own short list). An unconfigured
source's label is its key.

### How the owner uses it (admin)
Names are made-up; tests use a small made-up vault in a temporary folder.
1. **Mở Reader.** Vault Obsidian → Trang → **Đọc Ideaverse**: the tree on the left
   (`CORE`, `DOCS`, `IDEAS`… closed), in the middle "Chọn một trang ở cây bên trái để
   đọc."
2. **Đọc một trang.** CORE → Nhân Vật → `Lam Phong`: "Ideaverse / CORE / Nhân Vật",
   "Lam Phong", "Sửa lần cuối 15/12/2026 09:30", Thuộc tính `aliases: Tiểu Phong`; a
   cyan box titled "Tóm tắt" (`> [!abstract] Tóm tắt`), a closed box "Chi tiết"
   (`> [!note]- Chi tiết`) that opens on click, a table, `$$E = mc^2$$` as code. Right:
   Mục lục (Thân thế; Năng lực, with Linh văn under it), Liên kết tới trang này
   (`Hệ Thống Linh Văn (2 lần)`, `Thành Bạch Vân`).
3. **Theo liên kết.** `[[Thành Bạch Vân#Lịch sử]]` reads "Thành Bạch Vân > Lịch sử";
   resting on it shows the box at "Lịch sử"; a click opens that page at the heading.
   `[[Hắc Long]]` (no such page) is faded text with the tooltip "Không có trang này".
   `![[Bảng Nhân Vật.base]]` reads "Tệp Bảng Nhân Vật.base: mở trong Obsidian để xem."
4. **Sửa rồi xem lại.** After an edit in Obsidian, **Quét lại Ideaverse** in the Reader
   → back on the same page, the scan message from slice 1 on top, the new text shown.
5. **Trang đã đổi tên.** An old address of a renamed page → 404: "Không có trang này
   nữa (có thể đã đổi tên hoặc xoá trong Obsidian). Chọn trang ở cây bên trái.", with
   the tree.
6. **Trang không hiển thị được.** A page over 2 MB → "Không hiển thị được trang này:
   File lớn hơn 2 MB, app không đọc." Right after an app update, before a scan → "Trang
   này chưa được hiển thị. Bấm “Quét lại Ideaverse”."

### Texts
| Where | Text |
|:-|:-|
| Read views `<title>` | "Đọc vault" |
| Buttons, links | "Đọc Ideaverse"; "Đọc" (list column); "Đọc trang này"; "Quét lại Ideaverse"; "Danh sách trang"; "Hỏi trợ lý"; "Chỉ mục tìm kiếm" |
| Start | "Chọn một trang ở cây bên trái để đọc." |
| No pages | "Chưa quét vault. Bấm “Quét lại Ideaverse”." (slice 1) |
| Breadcrumbs | "Trang chủ › Vault Obsidian › Trang › Đọc" |
| Page labels | "Sửa lần cuối {time}"; "Thuộc tính"; "Vấn đề: {problems, joined by “; ”}"; "Mục lục"; "Liên kết tới trang này"; "({n} lần)" |
| No backlinks | "Chưa có trang nào liên kết tới trang này." |
| Empty page | "Trang trống." |
| Not read | "Không hiển thị được trang này: {problem}" |
| Not rendered yet | "Trang này chưa được hiển thị. Bấm “Quét lại Ideaverse”." |
| Page gone | "Không có trang này nữa (có thể đã đổi tên hoặc xoá trong Obsidian). Chọn trang ở cây bên trái." |
| Tooltips, file embed, remote image | as in the rendering table |

### Design
- `shared/markdown/`: `render.py` (`render_page`, `RenderLink`, `LinkState`),
  `callouts.py` (a token transform used only when rendering, so `parse_page` is
  unchanged), `sanitize.py` (`sanitize_html`, the allow-list); the link walk shared
  with `parser.py`.
- `apps/reader/`: `sources.py` (`configured()`, `sensitivity_of`, `label_of`),
  `selectors.py` (new), `schemas.py` and `api.py` (new), `services.py` (render step),
  `admin.py` (read views), `templates/reader/read.html`, `static/reader/reader.css`,
  `static/reader/preview.js`; migration `0002` adds `Page.html`.
- Ask-first: nh3 0.3.8 (approved 2026-12-15).
- Later, for the chunk index ([assistant.md](assistant.md) → Slice 3): `scan_hooks.py`
  (Registry: each hook gets the source key and every page's `ScannedText` inside the
  scan transaction, so `reader` imports no other app), the "Tìm trong vault" form above
  the tree in both read views, and a `reader_main` block in `read.html`.

### Deferred
Drawing math and mermaid (Phase 9);
transclusion of `![[page]]`; showing vault images and other files; previews inside a
preview; a PUBLIC-mode Reader screen (Phase 9); re-checking stored HTML when one source
gets folders of different sensitivity.

Known limit: a callout with an invalid type that mixes an escape and formatting
(`> [!a\_*b*] Title`) may lose the first letters of its title; valid types are
unaffected (review 2026-12-16).

Decisions (owner, 2026-12-16): read in admin with the PIN until Phase 9; math and mermaid
as code until Phase 9; a callout without a title shows its type in English, as Obsidian.
