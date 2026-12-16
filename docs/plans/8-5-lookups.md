# Plan 8.5 — deterministic lookups (`assistant`, `reader`)

Spec: [modules/assistant.md](../modules/assistant.md) → Slice 5 (slices 3–4 rules stay).
Every rule, label and message is there; copy the texts exactly. Templates:
`reader.selectors.backlinks` (visible links), `assistant/admin.py` `search_view` and
`templates/assistant/search.html` (a page in the Reader layout), `reader/api.py`
(404 through `PageNotFound`), `backend/tests/canary/`.

## Goal
"Tra cứu trang này" on every Reader page and `GET /api/assistant/pages/{id}/lookup`
give a page's first appearance in Cốt Truyện, every chapter it appears in, and its
pages one link away, read only from visible pages and chunks; no Ollama, no LLM.

## Approved ask-first items
None needed: no migration, no dependency, no sync or privacy-rule change. New endpoint
only (owner OK 2026-12-16 with the spec).

## Settled with this plan
- **`apps/reader/`**:
  - `sources.location_of(source_key: str, folder: str) -> str`: `label_of(key)` then
    the folder's segments, joined by ` / `. Use it in `admin.read_view` and in
    `assistant.selectors._results` (replace both inline joins).
  - `selectors.LinkDirection(StrEnum)`: `OUT = "out"`, `IN = "in"`, `BOTH = "both"`.
  - `selectors.RelatedPage(page_id, title, location, direction)` frozen;
    `related_pages(page, *, mode) -> list[RelatedPage]`: links with both ends in
    `visible_pages(mode=…)`, `target_page` set, other end ≠ `page`; one row per other
    page; ordered by `position`, then `pk`.
  - `selectors.link_sections(page, *, mode) -> dict[UUID, int | None]`: for each visible
    page ≠ `page` with a link whose `target_page` is `page`: the `order` of its last
    heading with `line` ≤ the smallest such link's `line`, else `None`.
- **`apps/assistant/`**:
  - `selectors._excerpt` → `excerpt` (public, same behaviour; callers updated).
  - `lookups.py` (new; import-linter layers: insert `"(lookups)"` between
    `"(indexing) : (vectors)"` and `"selectors"`). Constants `CHAPTER_SOURCE =
    "ideaverse"`, `CHAPTER_FOLDER = "CORE/Cốt Truyện"`.
    - pure: `chapter_number(value: object) -> Decimal | None` (str only, trimmed,
      fullmatch `[0-9]+(\.[0-9]+)?`); `page_names(title: str, frontmatter: dict) ->
      tuple[str, ...]` (spec → Names; written forms); `mentioned_name(text: str, names:
      Sequence[str]) -> str | None` (first name, in names order, whose normalized form
      occurs as whole words in the normalized text, spec → Names).
    - `Appearance(page_id, title, chapter, heading, path, reason, name, excerpt)` with
      `anchor` (`h-{heading}` or `None`); `Reason(StrEnum)`: `LINK = "link"`,
      `NAME = "name"`; `PageRef(id, title)`; `PageLookup(page, location, names,
      appearances, has_chapters, skipped, related)` with `first` (first appearance or
      `None`).
    - `lookup_page(page_id: UUID, *, mode: PrivacyMode) -> PageLookup`: one
      `transaction.atomic()`; `reader.selectors.get_page` (raises `PageNotFound`);
      chapters and skipped pages from `visible_pages(mode=…)` of `CHAPTER_SOURCE`
      (folder rule: NFC + casefold, equal to or under `CHAPTER_FOLDER` by segments),
      excluding the page; section texts from `visible_chunks(mode=…)` of those chapters
      (one query, ordered by `page_id`, `order`; consecutive chunks with the same
      `heading` joined by a space); evidence per spec → First appearance; `related_pages`.
      Logs: page id and counts only.
    - `REASON_TEXTS`, `DIRECTION_TEXTS`: the spec texts, used by the template and API.
  - `schemas.py`: `PageRefOut(id, title)`, `AppearanceOut(page_id, title, chapter,
    heading, anchor, path, reason, name, excerpt)`, `RelatedPageOut(page_id, title,
    location, direction)`, `LookupOut(names, first, appearances, has_chapters, skipped,
    related)`.
  - `api.py`: `GET /pages/{page_id}/lookup`, `response={200: LookupOut, 404: ErrorOut}`
    (reader's `ErrorOut`; 404 through the existing `PageNotFound` handler).
  - `admin.py`: `lookup/<uuid:page_id>/` named `assistant_chunk_lookup`, GET only,
    `_private_mode`; context as `reader.admin.read_view` needs for the tree (`tree`,
    `page`, `folders`, `is_nav_sidebar_enabled=False`) plus `lookup`; hidden or gone
    page → status 404 and the Reader's `page_gone` text.
  - `templates/assistant/lookup.html`: extends `reader/read.html`, overrides
    `reader_main` (spec → Lookup page; every field auto-escaped, no `|safe`).
- **`reader/templates/reader/read.html`**: the link "Tra cứu trang này" to
  `admin:assistant_chunk_lookup` at the top of `reader-side`.
- **Canary**: probe `GET /api/assistant/pages/{page_id}/lookup` with `targets=(Page,)`
  (the factory's PRIVATE page already links to the public page, so `related` would leak
  it). Owner-text test covers the new constants.

## Tests first (one line per rule)
- `chapter_number`: `"3"`, `" 03 "`, `"15.5"` → numbers; `"Extra 2"`, `""`, `"3."`,
  `"-1"`, `None`, a list, a dict → `None`.
- `page_names`: title first, then `aliases` list items or a single string, as written;
  non-string items ignored; one-character, empty and normalized repeats dropped.
- `mentioned_name`: case and punctuation ignored (`"lam phong,"`); diacritics kept
  (`Lâm Phong` no); whole words only (`Lam Phongvân` no); first name in names order.
- chapters: only `ideaverse` pages under `CORE/Cốt Truyện` (subfolder yes, `SANDBOX/`
  no, `CORE/Cốt Truyện khác` no); order by number as Decimal (`2` < `2.5` < `10`), ties
  by `position`; the looked-up page is never its own chapter; a non-number `chapter`
  → skipped, no key → neither; `has_chapters` false with none.
- evidence: link section by heading lines (`None` before the first heading); an embed
  and an `ambiguous` / `missing_heading` link count, `other_file` / `missing_page` do
  not; mention found across two chunks of one section; earliest section wins, a link
  wins a tie; frontmatter lines count; no link and no mention → not an appearance.
- appearance fields: `chapter` as written, `path` from the section's chunk (empty when
  none), `name` written form for `name`, `None` for `link`; excerpt per slice 3 rule.
- `related_pages`: out, in, both; once per page; self-links and links to unresolved
  targets ignored; order by `position`; a link with a hidden end is absent.
- privacy (every combination, small space): mode × the other end's source (`ideaverse`
  / an unconfigured source) for related pages and link sections; PUBLIC lookup of a
  PRIVATE page → `PageNotFound`; PRIVATE chunks never mention-match in PUBLIC mode.
- `location_of`: root page, nested folder; the Reader page and search results unchanged.
- api: walk-through 1 shape (`first`, `appearances`, `anchor`), 404 for an unknown id and
  for a PRIVATE page in PUBLIC mode; OpenAPI names unique.
- admin: walk-throughs 1–4 rendered (texts exact; links to `#h-{n}` or none; skipped
  list; no-chapter and not-found texts; names line absent when empty); GET only (POST
  → 405); PUBLIC mode → PIN redirect; gone page → 404 with the Reader text; the Reader
  page shows "Tra cứu trang này" linking to the lookup.
- canary: the new probe passes (PUBLIC sees no PRIVATE page; PRIVATE positive control).

## Risks
- Chapters' chunks are read in one query; fine for hundreds of chapters (estimate).
  Report if a dev lookup over 500 synthetic chapters takes > 1 s.
- The tie rule compares heading orders, not lines: a mention earlier on the same
  section as a link still reports the link (spec: a link wins a tie).

## What the owner can use
Reader → any page → **Tra cứu trang này**. Claude updates `docs/owner-guide.md` at
close.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; spec and
code names match; one commit `feat(assistant): deterministic lookups` (no push).

## Review
Round 1 (2026-12-16). Spec updated for both findings (Slice 5 → Chapters, First
appearance); copy the new rules.

1. **important**: `backend/apps/assistant/lookups.py:182`, `:203`. The excerpt uses the
   words of every name, so it starts at the earliest of any of them. Names `Lam Phong`,
   `Tiểu Phong`; section "Phong cảnh núi rừng… (300 characters) …cậu bé tên Tiểu Phong
   bước vào": the reason says "Nhắc tên “Tiểu Phong”" but the excerpt shows "Phong
   cảnh…" and ends before the name. Fix: for `Reason.NAME`,
   `excerpt(body, [normalize_name(name)])`; `link` keeps the names' words. Test: that
   scenario shows "Tiểu Phong" in the excerpt; a link-only section with no name gives its
   first 200 characters (fallback, not asserted today).
2. **important**: `backend/apps/assistant/lookups.py:144`, `:240`. `has_chapters` is
   computed after the looked-up page is excluded: Tra cứu on the vault's only chapter
   says "Chưa có chương nào. Tạo trang…", which is false. Fix: `has_chapters` is true
   when any visible numeric chapter exists, the page included; the page stays out of
   `appearances` and `skipped`. Test: the only chapter's lookup → `has_chapters` true,
   admin shows the not-found text.

Nits (once, fix if cheap):
- `lookups.py:27`: `normalize("NFC", CHAPTER_FOLDER).casefold()`, so both sides of the
  folder compare are NFC.
- `backend/tests/test_architecture.py:392`: `selector_files()` misses
  `assistant/lookups.py`; add it, and `chapter_number`, `page_names`, `mentioned_name`
  to `PURE_SELECTOR_HELPERS`.
- `lookups.py:160`: `str(written)` is redundant (`written` is a `str` there).
- `tests/test_lookups.py`: move the in-function `from apps.assistant.lookups import …`
  to module level.
- Tests: an `ok` embed and an `ambiguous` non-embed checked separately; admin
  walk-through 2 order (2 < 2.5 < 3) and walk-through 3 direction per page in the HTML.
- `backend/tests/canary/probes.py:158`: one comment that the chapter paths are guarded
  by the unit tests (`ideaverse` is PUBLIC, so the canary cannot reach them).
