# Plan 8.2 — Reader pages (`reader`)

Spec: [modules/reader.md](../modules/reader.md) → Slice 2 (Slice 1 for the index it
builds on). Every rule, label and message is there; copy the texts exactly. Templates:
`apps/reader` (slice 1 admin, scan, tests), `apps/feed/api.py` + `schemas.py` (router,
schemas), `apps/finance/static/finance/*.js` (admin JS), `backend/tests/canary/`.

## Goal
In admin (PRIVATE mode) the owner opens "Đọc Ideaverse", browses the tree, reads pages
rendered as Obsidian's reading view, follows links, sees Mục lục and backlinks, and gets
a hover preview. The API serves the same data, mode-aware, for Phase 9.

## Approved ask-first items
- Dependency **`nh3==0.3.8`** in `[project] dependencies`, `uv lock` (owner, 2026-12-15;
  checked on PyPI 2026-12-15). In `docs/tech-stack.md` drop "(slice 2)" and "not
  installed before" from its row.
- Migration `reader/0002`: add nullable `Page.html` (`TextField`). Schema only, no data
  migration; existing pages stay `null` until the next scan. No sync format change.

## Settled with this plan
- **`shared/markdown/`** (no Django):
  - `parser.py`: move the token walk that yields links in order into one helper used by
    both `parse_page` and `render_page`, so numbering can never differ. Add `alias` to
    the wikilink token's `meta` (heading text and `parse_page` results unchanged).
  - `render.py`: `LinkState(StrEnum)` (`resolved`, `missing_heading`, `missing_page`,
    `other_file`); `RenderLink(state, page_id: str | None = None, heading: int | None =
    None)` frozen; `render_page(text, *, page_id: str, links: Sequence[RenderLink]) ->
    str`: parse with the shared `_MARKDOWN`, check `len(links)` (else `ValueError`),
    apply `callouts.transform(tokens)`, render with our renderer rules (headings with
    `id`, wikilink, link/image by state and scheme, math, mermaid and `language-` fences
    per the spec table), drop frontmatter, then `sanitize_html`. Link text per spec.
  - `callouts.py`: `transform(tokens)` rewrites `blockquote_open/close` pairs whose
    first inline starts with `[!type]` (+/-, title) into the spec's div/details markup;
    nested quotes handled by walking every pair. Used only by `render_page`.
  - `sanitize.py`: `sanitize_html(html) -> str` with `nh3.clean(tags=…, attributes=…,
    attribute_filter=…, filter_style_properties=…, url_schemes={"http", "https",
    "mailto"}, link_rel="noopener noreferrer", strip_comments=True)`; the class, id,
    `data-callout` and `target` value rules live in `attribute_filter`.
  - Export `render_page`, `RenderLink`, `LinkState`, `sanitize_html` from `__init__`.
- **`apps/reader/`**:
  - `models.py`: `Page.html = TextField("HTML", null=True, blank=True)`; migration 0002.
  - `sources.py`: `configured() -> tuple[Source, ...]` (`(ideaverse(),)`),
    `sensitivity_of(key) -> Sensitivity` (unknown → PRIVATE), `label_of(key) -> str`
    (unknown → the key).
  - `selectors.py` (new): `class PageNotFound(Exception)`; `visible_pages(*, mode)`;
    `get_page(page_id, *, mode) -> Page` (prefetch headings by order);
    `page_tree(*, mode) -> list[SourceTree]` and `backlinks(page, *, mode) ->
    list[Backlink]` returning frozen dataclasses (`SourceTree(key, label, folders,
    pages)`, `FolderNode(name, folders, pages)`, `PageNode(id, title)`,
    `Backlink(page_id, title, folder, count)`). Tree order: `configured()` order then
    unknown keys sorted; subfolders by `vietnamese_sort_key(name)`, pages by position.
    Backlinks: incoming links whose from-page is in `visible_pages`, self excluded,
    grouped by from-page, ordered by its position.
  - `services.py`: keep the decoded text on `_ScannedPage`; after `_reresolve`, for every
    page read in this scan build `RenderLink`s from its rows by `order` (`ok`/`ambiguous`
    → resolved with `target_page_id`, `target_heading`) and `render_page`; pages not read
    as text (too large, not UTF-8) get `""`; unreadable pages are skipped (keep old
    HTML); `bulk_update(["html"])` only rows whose HTML changed. Inside the same atomic
    block; the message counts are unchanged.
  - `schemas.py` + `api.py` (new): `reader_router` with the two GETs of the spec,
    `request_mode(request)` → selectors; `ErrorOut(detail: str)` local (reader cannot
    import vault). `anchor` = `f"h-{order}"`.
  - `admin.py`: in `PageAdmin.get_urls` add `read/` (`reader_page_read_start`) and
    `read/<uuid:page_id>` (`reader_page_read`) before the defaults, through
    `admin_site.admin_view`; both call selectors with `request_mode(request)` and render
    `reader/read.html` (extends `admin/base_site.html`, overrides `title` with "Đọc
    vault", breadcrumbs per spec). Page gone → the same template, status 404, the
    spec text and the tree. `scan_view` reads `page` from POST: a valid UUID →
    redirect to `reader_page_read`; any other value (the start sends `"start"`) → the
    start; absent → the list as now.
    Object tools and the "Đọc" column per spec. `html` printed with `|safe` only.
  - `static/reader/reader.css` (layout, callout colours by group, missing/file link
    styles, math/mermaid code boxes, preview box) and `static/reader/preview.js`
    (vanilla, no dependency, ≤ ~100 lines; the content container carries
    `data-page-id` for `#h-n` links).
- **Elsewhere**: `config/api.py` mounts `reader_router` at `/reader` and maps
  `PageNotFound` to the same 404 body as `NotFoundError` (`NOT_FOUND`); import-linter
  "reader layers" → `["(admin) | (api)", "(schemas)", "services", "(selectors)",
  "(resolve) | (adapters) | (sources)", "models"]`; canary factory `_reader_pages`
  (PUBLIC Ideaverse page; PRIVATE pages under source `canary-private` with the canary in
  title, folder, html, frontmatter and a heading; a link between two PRIVATE pages; a
  PRIVATE page's link row to the PUBLIC page), ids in `public_ids` / `private_ids`,
  removed by `delete_private`; probes for both GETs (`returns_data=True`; detail with
  `targets=(Page,)`).

## Tests first (one line per rule)
- render: each row of the spec table (heading ids; resolved, missing heading, missing
  page, other file, same-page `#h-k`, page embed, file embed, md image in vault, remote
  and `data:` image, external link, `obsidian:`/`javascript:` → text); link text
  (alias, `target > heading`, heading only, markdown text); link count mismatch →
  `ValueError`; link *n* of `render_page` = link *n* of `parse_page` (hypothesis over
  generated pages with wikilinks, md links, code and comments); frontmatter and
  comments absent; math inline/block and mermaid escaped (`<`, `&`); fence class rule.
- callouts: each fold (none, `-`, `+`); case-insensitive type; title with a link (the
  link still counts); default title capitalised; bad type → `note`; nested two deep;
  plain blockquote untouched; empty content.
- sanitize: `script`, `iframe`, `img`, `on*` attributes, `javascript:` href, `style`
  with `position`/`background:url()` dropped; allowed style kept; foreign class and
  `id` dropped, `h-3` kept; `data-callout` value rule; `target` other than `_blank`
  dropped; HTML comment removed; Ideaverse-like `div`/`span` with `color` and `flex`.
- scan: HTML stored after the first scan; a new page re-renders another page's link
  from missing to resolved; unchanged rescan leaves `html` rows untouched (query count
  or `updated` check) and message unchanged; too large/not UTF-8 → `""`; unreadable
  keeps old HTML; `null` before the first scan.
- selectors: `sensitivity_of` unknown → PRIVATE; `visible_pages` every mode × source
  (configured PUBLIC, unknown) combination; tree order (folders first, Vietnamese order,
  open path), sources with no visible page left out; backlinks grouped, counted, self
  excluded, PRIVATE from-page dropped in PUBLIC and counted in PRIVATE; hidden id and
  random id raise the same `PageNotFound`.
- api: tree and detail shapes; 404 body equals a random id's; canary probes pass.
- admin: PUBLIC mode → PIN redirect; start with and without pages; walk-throughs 2–6
  on a made-up vault in `tmp_path` (labels, Mục lục, backlinks and "(2 lần)", callout
  markup, empty/not-read/not-rendered texts, 404 page with the tree); `<title>` has no
  page title; Mục lục hidden without headings; the no-backlinks text; "Danh sách trang";
  scan from the Reader returns to the page, from the start to the start; bad `page` →
  start; object tools and "Đọc" column; only `html` is unescaped (a `<b>` in a title or
  frontmatter value shows as text).
- architecture: `shared/markdown` still imports no Django; reader imports no feature
  app; selectors' `mode` keyword-only.

## Risks
- If nh3 ships no type hints, add a minimal `backend/nh3.pyi` (`mypy_path` is
  `backend`) rather than `ignore_missing_imports` (inference: it ships a `.pyi`).
- markdown-it's renderer rules for our `wikilink` token need `md.add_render_rule`;
  keep all custom rules in `render.py`.
- `preview.js` has no automated test until Playwright (Phase 9); Claude checks it in the
  browser at review.

## What the owner can use
Admin → Vault Obsidian → Trang → **Đọc Ideaverse**: tree, pages, links, Mục lục,
backlinks, hover preview; **Quét lại Ideaverse** from the Reader.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the
canary scan covers both endpoints; spec and code names match; one commit
`feat(reader): read vault pages in admin` (no push).

## Review
Round 1 (Claude, 2026-12-16). Browser check done on a made-up vault: tree, callouts,
TOC, backlinks, hover preview (open, close, Esc, cache), rescan back to the page and the
404 page all work. Spec updates from this review are already in `reader.md` → Slice 2.

1. **Important — `backend/apps/reader/schemas.py:15,20,26`: schema names collide in
   `/api/openapi.json`.** django-ninja merges components by class name without a check,
   so reader's `SourceOut` (mounted last) replaces film's and feed's: the document now
   gives `FilmOut.adapted_from` and every feed source endpoint the tree shape
   (verified: `api.get_openapi_schema()["components"]["schemas"]["SourceOut"]` has
   `folders, key, label, pages`). Phase 9 generates its types from this document.
   Fix: rename reader's to `ReaderSourceOut`, `ReaderFolderOut`, `ReaderPageRefOut`;
   rename film's older `SourceOut` to `AdaptedFromOut` (same fields); add a test in
   `backend/tests/test_api.py` that every `ninja.Schema` subclass under `apps/` used by
   the API has a unique `__name__` (identical `ErrorOut` shapes may share the name:
   allow only names whose JSON schemas are equal).
2. **Nit — `shared/markdown/render.py:110-113`:** `$$…$$` inside a line renders a `div`
   in a `p`; render `math_inline_double` as `<span class="math math-block">` and give
   `.math-block` `display: block` in `reader.css` (spec table updated). Test: text
   before and after stays in one paragraph.
3. **Nit — `shared/markdown/callouts.py:26-33`:** the title is cut by the marker length
   measured on `inline.content`, but text tokens are already unescaped:
   `> [!a\_b] Title` shows "itle". Match the marker on the first `text` child instead.
   Test with that input.
4. **Nit — `shared/markdown/sanitize.py:41-50`:** allow `start` on `ol`, digits only
   (spec updated). Test: `1. a` / paragraph / `3. c` keeps `start="3"`.
5. **Nit — `apps/reader/admin.py` (read views):** hide Django admin's left menu on the
   read views (`is_nav_sidebar_enabled: False` in their context; spec updated). Test:
   the read page has no `nav-sidebar`.
6. **Nit — `apps/reader/selectors.py:76-79` and `sources.py:25-28`:** the rule
   "configured PUBLIC source, else PRIVATE" is written twice. Build `visible_pages`'s key
   list from `sensitivity_of`. Test: a source configured as PRIVATE (monkeypatched
   `configured()`) is hidden in PUBLIC mode and shown in PRIVATE mode.
7. **Nit — `apps/reader/api.py:41`:** `page.headings.all()` is ORM access in `api.py`.
   Let `get_page` (or a small selector result) hand the headings over as a tuple.
8. **Nit — `shared/markdown/render.py:18`:** it imports `_MARKDOWN`,
   `_configure_markdown`, `_link_tokens` from `parser.py`; make the shared ones public
   names (no leading underscore).
