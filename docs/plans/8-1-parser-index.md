# Plan 8.1 — Shared markdown parser and vault index (`reader`)

Spec: [modules/reader.md](../modules/reader.md) → Slice 1. Every rule, label and message
is there; copy the texts exactly. Templates: `apps/feed` (local not-synced models, a
read-only admin with a button, `adapters.py`), `apps/portability/markdown.py`
(`yaml.compose`, problem line numbers), `shared/text.py` (`vietnamese_sort_key`).

## Goal
In admin (PRIVATE mode) the owner clicks "Quét lại Ideaverse", sees every page of the
vault with its headings and links, and finds broken links to fix in Obsidian.

## Approved ask-first items (owner, 2026-12-15)
- Dependencies **`markdown-it-py==4.3.0`** and **`mdit-py-plugins==0.7.0`** in
  `[project] dependencies`; `uv lock`. Both ship type hints. (nh3 is approved for slice
  2: do not add it now.) Versions and reasons: `docs/tech-stack.md`.
- New app label **`reader`** (reserved in ADR-0001) with its first migration: three new
  tables, no data migration. No change to the sync format.

## Settled with this plan
- **`backend/shared/markdown/`** (no Django; `# Pattern: Plugin` on the two rules):
  `__init__.py` exports `parse_page`, `heading_key`, `ParsedPage`, `ParsedHeading`,
  `ParsedLink`. `parser.py` builds one module-level `MarkdownIt("commonmark",
  {"html": True})` with `.enable(["table", "strikethrough"])`, `front_matter_plugin`,
  `dollarmath_plugin`, and our rules. `comments.py`: strip `%%…%%` from the text before
  parsing, keeping line count (replace comment characters, not newlines, so `line` stays
  the file line); `%%` inside code spans and fences is not a comment. `wikilinks.py`:
  inline rule before `link` producing a `wikilink` token with `meta` {target, heading,
  embed} (`\|` read as `|`). `frontmatter.py`: `read_frontmatter(raw, first_line) ->
  (dict, problems)` per spec (compose only; detect aliases with `yaml.parse` events
  before composing). `parse_page(text: str) -> ParsedPage(frontmatter, headings, links,
  problems)`: frozen dataclasses of tuples. Heading text: children `text`, `code_inline`
  and `wikilink` (alias, else target, else heading) joined. Markdown links: `link_open`
  and `image` tokens whose `href`/`src` has no scheme (`urllib.parse.urlsplit().scheme
  == ""`), `unquote`d, `#` splits the heading. `heading_key` per spec.
- **`apps/reader/`** (add to `INSTALLED_APPS`; `ReaderConfig` verbose name "Vault
  Obsidian"):
  - `models.py`: `LinkStatus(TextChoices)` with the spec labels; `Page`, `PageHeading`,
    `PageLink` as in the spec table; `Page.id` default `shared.ids.new_id`; Vietnamese
    verbose names; `__str__` = id.
  - `sources.py`: `Source(key, label, root: Path | None, sensitivity)` frozen;
    `ideaverse() -> Source` from `settings.IDEAVERSE_DIR`, PUBLIC.
  - `adapters.py`: `VaultFolder` Protocol: `walk() -> Iterator[FileInfo(path: str,
    size: int, modified_at: datetime)]` (relative POSIX NFC paths, skips `.git/`, never
    follows symlinks or junctions: `os.walk(followlinks=False)` plus `is_symlink()` /
    `is_junction()` checks) and `read(path) -> bytes` (raises `OSError`). `LocalFolder`
    implements it; tests use `tmp_path` with real files.
  - `resolve.py` (pure): `resolve_links(pages: Sequence[PageRef], other_files:
    Sequence[str], links) -> list[Resolution(status, target_path | None, heading_order
    | None)]` with the spec's eight steps; `PageRef(path, headings: tuple[(order,
    key)])`. Indexes by casefolded full path and by name built once.
  - `services.py`: errors `ReaderError(message)` → `SourceNotConfigured`,
    `SourceFolderMissing`, `TooManyFiles` (messages from the spec). `scan_source(source,
    *, now, folder: VaultFolder | None = None) -> ScanResult(total, new, changed,
    removed, broken, problem_pages)`; `ScanResult.message(label)` gives the two spec
    texts. Order: check root → walk (count > 20,000 → `TooManyFiles` before reading) →
    read and parse pages outside `transaction.atomic()` → inside one atomic block load
    the source's pages, insert/update/delete, replace headings and links of changed and
    new pages, set `position` (sort by `tuple(vietnamese_sort_key(part) for part in
    path.split("/"))`, then path), re-resolve every link and bulk-update `status`,
    `target_page`, `target_heading`. Logs: key, counts, ms only.
  - `admin.py`: no add/change/delete permission. `PageAdmin`: `list_display` (Trang,
    Thư mục, Heading, Liên kết ra, Liên kết tới, Vấn đề, Sửa lần cuối) with annotated
    counts; `ordering=("position",)`; `list_per_page=500`; no `search_fields`; filter
    "Vấn đề" (Có / Không); change list template with the button (POST to
    `scan/`, name `reader_page_scan`, `require_POST`) and the help text; empty-list
    text; read-only change view with Đường dẫn, Nguồn, Sửa lần cuối, Cỡ
    (`filesizeformat`), Frontmatter (one `key: value` line per key; lists joined with
    ", "), Vấn đề, and the three tables (Heading, Liên kết ra, Liên kết tới).
    `PageLinkAdmin`: Từ trang (link to the page), Dòng, Liên kết (`target#heading`,
    `#heading` alone for an empty target, " (nhúng)" when embed), Trạng thái, Tới trang;
    filter Trạng thái (Hỏng default when no parameter, Nhiều trang cùng tên, Tệp không
    phải trang, Đúng, Tất cả); ordering page position, then line. Scan errors →
    `messages.error(ReaderError.message)`.
- **Settings**: `IDEAVERSE_DIR: Path | None = None` in `base.py`; `env.ideaverse_path()`
  in `dev.py` and `prod.py`; `test.py` leaves `None`.
- **Elsewhere**: import-linter: new contract "reader layers" with `containers =
  ["apps.reader"]`, `layers = ["(admin)", "services", "(resolve) | (adapters) |
  (sources)", "models"]`; `"reader"` joins `CROSS_CUTTING` in `test_architecture.py`;
  a test that `shared/markdown` imports no Django; `test_outbox_complete.py` lists the
  three models as `NOT_SYNCED` with the spec's reason. Glossary rows Trang/Page and Vault
  Obsidian are already in `docs/glossary.md`.

## Tests first (one line per rule)
- parser frontmatter: none; values keep written text; null/empty; list and map; syntax
  error line = file line; not a mapping; alias/anchor refused fast; problems keep `{}`.
- parser headings: ATX and setext; order and level; file line with frontmatter; plain
  text from bold, code, wikilink alias; none from code block, `$$` math or comment.
- parser links: each wikilink form of the spec; `[[#h]]`; `#h1#h2` → `h2`; `#^id` no
  heading; embed; `\|` in a table; markdown link and image, `%20` decoded, `#` heading;
  `https:`/`mailto:` ignored; none in code span, fence, math, comment; line numbers;
  an inline `#tag` is neither a link nor a heading.
- comments: inline, multi-line, Waypoint markers keep the list between them; `%%` in
  code kept; lines after a multi-line comment keep their numbers.
- `heading_key`: case, NFC, the listed characters, spaces.
- resolve: empty target; markdown relative then root; `..` above the root → missing;
  path equal, path suffix; name; same-folder pick and shortest path → ambiguous; other
  file by name and path; missing page; missing heading; block ref not checked; `.md`
  and `./` dropped; casefold.
- scan: walk-throughs 1, 2 and 5 on a made-up vault in `tmp_path`; hidden folders,
  `.git` skipped; `.MD` accepted; ids kept on rescan, rename → new id; deleted file →
  rows gone; unchanged rescan message; > 20,000 files and missing/unset root change
  nothing; > 2 MB; not UTF-8; BOM; CRLF; unreadable file keeps old rows; symlink not
  followed (skip when the OS refuses to create one); Vietnamese `position`; counts in
  the message; no path or title in logs (caplog).
- admin: PUBLIC mode redirects to the PIN page; button runs the scan and shows the
  message; list columns, order, "Vấn đề" filter, empty text, no search box; page view
  tables; Liên kết default "Hỏng" and the other filters; no add/change/delete.
- architecture: `shared/markdown` imports no Django; `reader` imports no feature app;
  import-linter contract; outbox table lists the three models.

## Risks
- markdown-it-py's table splitting may already eat `\|`: then handle it in the wikilink
  rule on the cell's text; the test decides.
- Symlink creation needs privileges on Windows: that one test skips when refused.

## What the owner can use
Admin → Vault Obsidian: Trang (with "Quét lại Ideaverse") and Liên kết (broken links).

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; spec and
plan match. Claude updates `docs/owner-guide.md` when closing.

## Review
Round 1 (Claude, 2026-12-15) of `81e03aa`: gate green; privacy review found no leak.
The spec now settles every behaviour below
([reader.md](../modules/reader.md) → Slice 1); copy its texts.

1. **important — `apps/reader/adapters.py:37-86, 96-149`: the adapter guards against
   races the plan did not ask for, and most of it is untested.** The ctypes
   `GetFinalPathNameByHandleW` check, `_read_posix` (the app runs only on Windows, so it
   never runs), `_windows_host_path`, the root `samestat` check and the per-directory
   `resolve().parts` check defend against a file swapped for a link mid-scan by someone
   who could edit the vault anyway; the result would only be text in PRIVATE admin.
   Failure: a later edit breaks the final-path comparison and every page shows "Không
   đọc được file lúc quét."; no test notices. Fix: keep the walk as it is
   (`followlinks=False`, skip `.git`, skip link dirs and files, NFC map); `read(path)`
   looks up the listed `Path`, raises `OSError` if it or any folder between it and the
   root is a link, then `open("rb").read(MAX_PAGE_BYTES + 1)`. Delete the rest named
   above. Two paths equal after NFC: keep the first, skip the other (no error); test it
   with a fake or, if the filesystem refuses, skip the test.
2. **important — `apps/reader/admin.py:126-131, 236-248, 266-268` and
   `templates/reader/page_list.html:2-7`: scan feedback uses a cache keyed on a hash of
   the session cookie instead of `messages`** (plan: `messages.error`; feed and sync use
   `message_user`). The texts hold counts and the configured folder, no PRIVATE data, so
   the PIN page showing them is harmless. Failure: no session cookie → the click shows
   nothing; the next admin button copies one of two patterns. Fix:
   `self.message_user(request, text, level=messages.SUCCESS / messages.ERROR)` in
   `scan_view`; delete `_scan_notice_key`, `_SCAN_NOTICE_TIMEOUT`, the
   `changelist_view` override, the template's `messages` block and
   `test_pending_scan_error_is_only_shown_in_the_private_session_that_scanned`.
3. **important — `apps/reader/services.py:238`: a configured folder that is itself a
   junction or symlink gets "Không thấy thư mục Ideaverse".** Failure: the owner moves
   the vault to D:\ and leaves a junction in Downloads; the app says the folder does not
   exist. Fix: check only `root.is_dir()`; `LocalFolder` walks `root.resolve()` (links
   under it are still skipped). Test with a junction root (the existing junction helper).

Nits (fix in the same round, each with its test):
- `shared/markdown/parser.py:22`: `dollarmath_plugin(..., allow_space=False,
  allow_digits=False)`; `giá $5 và [[Lam Phong]] $10` keeps its link (today it is lost).
- `shared/markdown/comments.py:46-47`: an unclosed `%%` hides the rest of the file
  (today `a\n%% open\n[[Hidden]]` indexes `Hidden`).
- `shared/markdown/parser.py:105-110`: `softbreak` in a heading is a space (today a
  two-line setext heading reads "Line oneLine two").
- `apps/reader/admin.py:168` and the "Liên kết tới" table: leave out the page's own
  links (`target_page_id == page_id`).
- `apps/reader/tests/test_scan.py:62-64`: assert the `Reader scan source=ideaverse`
  record exists before checking that no name is logged.
- `tests/test_reader_markdown.py`: a nested-alias (billion laughs) frontmatter returns
  the anchor problem.
- `apps/reader/tests/test_admin.py:67-76`: check the column headers (`<th>` texts or
  `cl.list_display`), not words that also appear in breadcrumbs.
- A test that `str()` of `Page`, `PageHeading` and `PageLink` is the id.
