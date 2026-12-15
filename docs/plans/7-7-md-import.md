# Plan 7.7 — Import from markdown files, and Ghi chú (`portability`)

Spec: [modules/portability.md](../modules/portability.md) → Import from markdown files
(and Import from CSV or JSON, which still holds). Every rule, label and message is there;
copy the texts exactly. Templates: slice 6's code in `apps/portability/`,
`apps/fiction/imports.py`, `apps/knowledge/services.py` (`create_note`, `clean_body`).

## Goal
In admin (PRIVATE mode) the owner picks one or many `.md` files (Obsidian notes) and
imports them as Truyện, Phim or Ghi chú through the slice 6 preview and write; Ghi chú
also imports from CSV and JSON.

## Approved ask-first items (owner, 2026-12-15)
- Dependency **`pyyaml==6.0.4`** in `[project] dependencies` (version and reasons in
  `docs/tech-stack.md`; stubs `types-pyyaml` already come with django-stubs). `uv lock`.
- No model, no migration, no sync format change. If the work seems to need one, stop.

## Settled with this plan
- **`parse.py`**: `FileKind.MARKDOWN = "md"`; `UploadFile(name: str, data: bytes)` and
  `Upload(file_kind, files: tuple[UploadFile, ...])` (frozen dataclasses);
  `_clean_text` becomes public `clean_text`. `RawRow` gains `label: str` ("Dòng 7",
  "Mục 7", or the file name), `reference: str` for "trùng với …" ("dòng 7", "mục 7",
  `file “a.md”`) and `problems: tuple[str, ...]` (row-level messages). `read_upload(
  upload, *, columns: Mapping[str, str], long_text: str, keep_unknown) -> RawFile`:
  CSV/JSON need exactly one file and go to `read_file` as today; MD goes to
  `markdown.read_markdown`. `columns` maps `heading_key(name)` → canonical heading,
  aliases included. New constant `TOO_LARGE_MARKDOWN` (spec text).
- **`markdown.py`** (pure, no Django; `# Pattern: Strategy` for `keep_unknown`):
  `read_markdown(files, *, columns, long_text, keep_unknown) -> RawFile`. Totals first
  (> 1,000 files or > `MAX_BYTES` summed → `FileError(TOO_LARGE_MARKDOWN)`). Files
  sorted by `(vietnamese_sort_key(name), name)`, numbered from 1. Per file: decode
  `utf-8-sig` (error → that row's problem), NFC, CRLF/CR → LF; split frontmatter (first
  line `---`, closing `---` or `...`); `yaml.compose(text, Loader=yaml.SafeLoader)` only
  (never `load`); `yaml.MarkedYAMLError` → syntax problem with line =
  `mark.line + 2`, where `mark` is `context_mark` when `error.context` starts with "while
  scanning", else `problem_mark` (fallback `context_mark`, else 2) (Review round 1); `RecursionError` and other
  `yaml.YAMLError` → syntax problem at line 2. Root `None` = empty; not a `MappingNode`
  or a non-scalar key → "Not key–value". Known key (via `columns`): `ScalarNode` with tag
  `…:null` → `None`, with a standard tag (str, int, float, bool, timestamp) →
  `clean_text(node.value)` (the written text); `SequenceNode` of such scalars (nulls
  skipped) → `list[str]`; anything else, an explicit non-standard tag or a lone surrogate
  → listed in `issues`. Repeated key (same canonical column, or same unknown key text) →
  "Same key twice" naming the later key as written. Unknown key → raw text
  `text[key.start_mark.index:value.end_mark.index].rstrip()`, kept in order. Title and
  body per spec → Title / Body (H1 regex `^# (.+)$`; long-text heading match with
  `heading_key`, any level `#{1,6} `). Long text = frontmatter value or body (both
  non-empty → "Long text in both places"), then `keep_unknown(text, kept_lines)`:
  `after_text` → `text + "\n\nThông tin khác từ file:\n" + lines` (no leading blank lines
  when text is empty); `as_frontmatter` → `"---\n" + lines + "\n---\n\n" + text`
  (`"---\n…\n---"` when text is empty); no kept lines → text unchanged. Title goes in
  `cells["Tên"]`. `RawFile.headings` = canonical headings seen.
- **`importers.py`**: `Column.aliases: tuple[str, ...] = ()`; `Importer.long_text: str`
  and `Importer.keep_unknown: KeepUnknown` (`Callable[[str, str], str]`).
- **`entry_columns.py`** (new; moved out of `work_columns.py`): `NAME_COLUMNS` (Tên with
  alias `title`, Tên khác with `aliases`), `TAG_COLUMN` (alias `tags`), `FLAG_COLUMNS`
  (Yêu thích, NSFW, Riêng tư); helpers `cell_text`, `read_label`, `read_int`,
  `valid_name`, `name_error`; `EntryValues(names, tags, favorite, nsfw,
  sensitivity_override)` with `new_names()`; `check_entry_cells(cells, *, mode, context)
  -> (EntryValues, errors)` (names, "trùng với {reference}", tags, flags);
  `write_entry_extras(entry_id, values, *, mode, now)` (tags, favourite).
  `work_columns.py` keeps the work fields and Điểm: `WorkValues(entry, work, rating)`;
  column order unchanged; fiction, film and `people/imports.py` updated to the new homes.
  Works use `long_text="Nhận xét"`, `keep_unknown=after_text`.
- **`apps/knowledge/imports.py`** (new): columns Tên (aliases `title`, `Tiêu đề`), Tên
  khác, Tag, Yêu thích, NSFW, Riêng tư, Nội dung (how/examples from the spec table);
  `NoteValues(entry, body)`; `check` adds "Nội dung too long" when
  `len(clean_multiline(body)) > NOTE_BODY_MAX`; `write` → `create_note(names, body, nsfw,
  sensitivity_override)` then `write_entry_extras`. `IMPORTER(module="notes", title="Ghi
  chú", noun="ghi chú", kind=Note.entry_kind(), long_text="Nội dung",
  keep_unknown=as_frontmatter)`, registered in `KnowledgeConfig.ready()`.
- **`selectors.py`**: `preview_import(module, *, mode, upload: Upload)`; `_headings`
  accepts aliases (a column and its alias both present → "Cột “{h}” có hai lần."); rows
  use `raw.label`/`raw.reference`; `problems` → `RowError(None, message)`; table first
  column "File" for MD; fingerprint hashes every file's name and SHA-256 in order.
- **`services.py`**: `run_import(module, *, mode, now, upload, chosen, fingerprint)`.
  Logs unchanged: module, file kind, counts; never a file name.
- **`admin_views.py`**: `request.FILES.getlist("file")` → `Upload` (all `.md`, case
  ignored → MD; exactly one `.csv`/`.json` → that kind; several not all `.md` → spec
  text; none or other → "Wrong extension"); summed size check before reading. Session
  value `{module, file_kind, files: [{name, b64}], sha256 (over names and data), at}`.
  `_page` adds the markdown example (spec → Texts (markdown)). Template:
  `accept=".csv,.json,.md" multiple`, new label, help and "Ví dụ file .md" block.
- **Settings** (`config/settings/base.py`): `DATA_UPLOAD_MAX_NUMBER_FILES = 1000`.
- **Slice 6 nits**: `people/imports._credit_role` treats empty parentheses ("X ()") like
  none (the column's default role; "Người tham gia khác" keeps its role-missing text);
  `vault.selectors.find_reference`'s `cache` is required keyword-only (drop the `None`
  path; update callers and tests); the import canary also probes POST `action=import`
  and `action=cancel`.
- **Elsewhere**: import-linter portability layers → `[..., "(exporters) |
  (work_columns)", "(entry_columns)", "importers", "(markdown)", "(render) | (parse)"]`;
  `test_outbox_complete.py` covers a notes import.

## Tests first (one line per rule)
- markdown reading: no frontmatter → file-name title, whole body; H1 gives the title and
  leaves the body; Tên + equal H1 → H1 dropped; different H1 kept; first `## Nhận xét`
  (works) / `## Nội dung` (notes) dropped, not when later; blank space trimmed.
- keys: casefold and spaces; `title`/`aliases`/`tags`/`Tiêu đề` (notes only); list and
  `;` text in several-values columns; list in a one-value column → shape error.
- values: `9.5`, `2026-03-01`, `true` keep their text; `~`/`null`/empty → empty; nested
  map or list, `!!python/object` → shape error (nothing runs); alias-bomb frontmatter is
  read fast with an error or kept text.
- unknown keys: verbatim with a multi-line list, file order; `after_text` and
  `as_frontmatter` exact strings, with and without body; Nội dung limit counts them.
- problems per file: not closed; syntax line = file line (walk-through 2: line 3); not a
  mapping; same key twice (incl. Tên + `title`); not UTF-8; BOM; CRLF; `...` closes;
  empty frontmatter; long text in both places; other files still checked.
- files: Vietnamese file-name order; label = file name; same title in two files → "Tên:
  trùng với file “a.md”."; `.MD` accepted; > 1,000 files and > 2 MB → markdown text;
  several with a `.csv`, two `.csv` → spec text; a `.txt` → wrong extension; an empty
  file, or an empty `Tên:`, imports by its file name.
- notes importer: CSV with "Tiêu đề", JSON, md; NSFW/Riêng tư → PRIVATE; tags,
  favourite; "Điểm" heading refused as unknown; Đã có unticked; outbox rows.
- CSV/JSON aliases: `title`, `tags` accepted; heading plus its alias → repeated heading.
- end to end: walk-throughs 1 (exact Nhận xét), 2 and 3 through the admin client;
  changed meanwhile with md files; session holds all files and expires; notes template
  `notes-template.csv`; box link on the Ghi chú row; page label, help and md example.
- nits: "Lê Hà ()" in Diễn viên → actor, no error; `find_reference` without `cache` is
  a type error (call sites pass one); canary with the new probes.
- canary: md preview probes for fiction, film, notes and a notes CSV probe (same
  scan/positive control/differential as slice 6); no file name or cell in logs.
- architecture: `portability` imports no feature app; `markdown.py` imports no Django.

## Risks
- More than 1,000 files → Django's plain 400 page (known limit in the spec).
- PyYAML's pure-Python `SafeLoader` on 2 MB: estimate well under a second.

## What the owner can use
"Nhập từ file" for Truyện, Phim and Ghi chú with `.md` files (one or many), CSV or JSON.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; spec and
plan match. Claude updates `docs/owner-guide.md` when closing.

## Review
Round 1 (2026-12-15). Gate on 9b59427: green (10/10). Reviewers: `code-reviewer`, `privacy-reviewer`.

**Important**
1. `backend/apps/portability/markdown.py:72-73` — the syntax-error line is one too
   high when the bad line is not the frontmatter's last. Verified: `Tác giả: A\nTrạng
   thái Đã đọc\nĐiểm: 9.5` gives "dòng 4" (spec walk-through 2 says 3). PyYAML reports
   a missing `:` as context "while scanning a simple key" with `context_mark` on the key
   line and `problem_mark` on the next line; an unclosed quote ("while scanning a quoted
   scalar") likewise points `problem_mark` past the end. Fix: use `context_mark` when
   `error.context` starts with "while scanning", otherwise `problem_mark` (then
   `context_mark`, then 2). Tests: the walk-through 2 layout with a key after the bad
   line → "dòng 3"; `a: "x\nb: 3` → "dòng 2"; keep the existing last-line case.

**Nits** (fix while here)
- `parse.py:213` / `pyproject.toml` `ignore_imports`: `read_upload` imports `markdown`
  inside a function, a `parse ↔ markdown` cycle hidden from the layers contract. Move
  `read_upload` into `markdown.py` (it already imports `parse`) and drop the ignore.
- `knowledge/imports.py:36-40` repeats the 200 000 rule; call `services.clean_body` and
  map `InvalidNoteBody` to the spec's row message.
- `import.html` "Các cột": show each column's aliases, e.g. "Tên (hoặc title, Tiêu đề)",
  so the page says what the spec's Ghi chú table says.
- Tests: a notes `.md` with `Riêng tư: true` / `NSFW: x` is hidden in PUBLIC mode (and
  the `.md` replay test's fiction too); the import canary test asserts the canary is not
  in `caplog` at DEBUG; the md canary probes upload two `.md` files.
