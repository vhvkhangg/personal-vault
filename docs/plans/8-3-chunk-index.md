# Plan 8.3 — chunk index and Reader search (`assistant`)

Spec: [modules/assistant.md](../modules/assistant.md) → Slice 3 (pages and parser:
[modules/reader.md](../modules/reader.md)). Every rule, label and message is there; copy
the texts exactly. Templates: `apps/reader` (scan, admin read views, api, tests),
`apps/vault/adapters.py` + `migrations/0009_search_index.py` (FTS5 rows, quoting),
`apps/sync/timer.py` (daemon thread, own connection), `backend/tests/canary/`.

## Goal
In admin (PRIVATE mode) the owner types in "Tìm trong vault" in the Reader and gets pages
opened at their best heading, found by words at once after a scan and by meaning once
Ollama has computed the vectors in the background. The API answers the same search,
mode-aware, for Phase 9.

## Approved ask-first items
- New Django app, label **`assistant`** (brief §5 names it; owner OK 2026-12-16):
  `INSTALLED_APPS`, `config/api.py` mounts `assistant_router` at `/assistant`.
- Migration `assistant/0001`: `Chunk` plus two FTS5 tables (`RunSQL`, reversible, as
  vault 0009). New tables only; no data migration; no sync format change.
- **No new dependency**: Ollama over `urllib.request`, vectors with `array("f")` and
  `math.sumprod`. Ollama 0.40.20 and `bge-m3` are installed on the laptop (owner tool).

## Settled with this plan
- **`shared/markdown/`** (no Django):
  - `frontmatter.py`: `frontmatter_text(frontmatter) -> str`, moved from
    `PageAdmin.frontmatter_text`/`_value_text` (admin now calls it; output unchanged).
  - `render.py`: expose the link-text rule as `link_text(...)` for `sections.py`.
  - `sections.py`: `Section(heading: int | None, path: tuple[str, ...], text: str)`
    frozen; `page_sections(text) -> tuple[Section, ...]` walking the shared `MARKDOWN`
    tokens per the spec (heading numbers = `parse_page` order; callout marker stripped
    here, not through `callouts.transform`). Export both from `__init__`.
- **`apps/reader/`**:
  - `scan_hooks.py`: `ScannedText(page_id: UUID, title: str, text: str | None)` frozen;
    `Hook = Callable[[str, Sequence[ScannedText]], None]`; `register(hook)`, `hooks()`
    (tuple). Pattern comment: Registry.
  - `services._save_scan`: after `_store_html`, inside the same atomic block, call every
    hook with `source` and one `ScannedText` per page after the scan (in `position`
    order): `text` = decoded text; `""` when `parsed` has the too-large or not-UTF-8
    problem; `None` when the file could not be read.
  - `templates/reader/read.html`: wrap the page/start/gone part and the side column in
    `{% block reader_main %}`; add the search form above the tree (spec → Reader search).
  - import-linter "reader layers": add `(scan_hooks)` beside `(sources)`.
- **`apps/assistant/`** (layers `(admin) | (api)` → `(schemas)` → `(indexing) |
  (vectors)` → `selectors` → `(chunking)` → `adapters` → `models`):
  - `apps.py`: `AssistantConfig(verbose_name="Trợ lý")`, `ready()` registers
    `indexing.index_source` in `reader.scan_hooks`.
  - `models.py`: `Chunk` per the spec table; `Sensitivity` choices from `shared.privacy`.
  - `chunking.py`: `ChunkText(order, heading, path, body)` frozen,
    `chunk_page(title, sections)`, `embed_text(title, path, body)`, `MAX_CHUNK = 1500`.
  - `adapters.py`: `Embedder` Protocol; `OllamaEmbedder(url, model)`;
    `default_embedder()` from settings (`None` URL → an embedder that raises
    `OllamaNotConfigured`); errors `OllamaError` base with `OllamaNotConfigured`,
    `OllamaUnavailable`, `EmbedModelMissing`, `OllamaFailed(status)`; FTS helpers
    `write_rows(chunk, *, public)`, `delete_rows(numbers)`, `words_match(query, *,
    public) -> list[int]` (ranked numbers, visible filter applied in SQL before
    `LIMIT 50`); `pack(vector) -> bytes` / `unpack(bytes)` (float32 little-endian).
  - `indexing.py`: `index_source(source_key, pages)` per spec → Keeping the index in step
    (`number` = max + 1 for new chunks; vector reuse by `sha256` within the page; delete
    removed pages' chunks and FTS rows; re-flag; `transaction.on_commit(start_vectors)`).
    Log line: source, chunk counts, ms.
  - `vectors.py`: `embed_pending(*, embedder) -> int`; the conditional store is
    `Chunk.objects.filter(pk=…, sha256=sent).update(vector=…, vector_model=…)`;
    `start_vectors()` (non-blocking `Lock`, thread `pv-vectors`, `close_old_connections`
    before and after, does nothing when not configured); `vector_status() ->
    VectorStatus(running, problem)`. Problem texts from the spec's Texts table.
  - `selectors.py`: `visible_chunks(*, mode)` (both checks of the spec);
    `search_chunks(text, *, mode, embedder) -> ChunkSearch(hits, words_only)`;
    `search_pages(text, *, mode, embedder) -> PageSearch(results, words_only)` with
    `PageHit(page_id, title, folder, source_label, heading, path, excerpt)`;
    `index_counts(*, mode) -> IndexCounts(chunks, pages, with_vector)`;
    `WordsOnly(StrEnum)` and `note_for(words_only) -> str | None`.
  - `schemas.py` + `api.py`: `AssistantSearchIn(text: str, 1–200)`, `AssistantHitOut`,
    `AssistantSearchOut`; `POST /search` → `search_pages(..., embedder=default_embedder())`.
  - `admin.py`: `ChunkAdmin` read-only, `has_module_permission` False, `get_urls` with
    `search/` (`assistant_chunk_search`, GET and POST) and `vectors/`
    (`assistant_chunk_vectors`, POST only); PRIVATE mode as reader's `_private_mode`;
    context = reader's `page_tree` + results + counts + status; template
    `assistant/search.html` extends `reader/read.html`, fills `reader_main`.
- **Elsewhere**: settings `OLLAMA_URL` (base/test `None`, dev/prod
  `"http://127.0.0.1:11434"`), `EMBED_MODEL = "bge-m3"` (base); `test_architecture.py`:
  `CROSS_CUTTING` + `assistant`, may import `{"reader"}`; `test_outbox_complete.py`:
  `Chunk` NOT_SYNCED with the spec's reason; import-linter `assistant layers` contract;
  canary: `_reader_pages` also calls `index_source` for its PUBLIC page and its
  `canary-private` pages (text with `CANARY-PRIVATE` in a heading, body and
  frontmatter), removed by `delete_private`; probe `POST /api/assistant/search` with the
  canary and each PRIVATE title as `text` (`returns_data=True`); owner text test covers
  the new labels.

## Tests first (one line per rule)
- sections: heading numbers equal `parse_page`; text before the first heading has
  `heading None`; path nesting (h2 › h3, then a new h2 resets); frontmatter lines first;
  each block kind of the spec (links as shown, list `- `, table ` | `, callout marker
  dropped and title kept, code and math kept, HTML text, comments absent); NFC; blank
  lines collapsed; `frontmatter_text` output unchanged for admin.
- chunking: one chunk per non-empty section; 1 500 cut at blank line, line end, space,
  hard (each ≤ 1 500, nothing lost); empty page → one title-only chunk; `embed_text`
  with and without path; order numbers.
- indexing: first scan creates chunks and FTS rows; unchanged rescan changes no row;
  one edited section → only its chunk changes and keeps others' vectors; moved text keeps
  its vector by `sha256`; FTS rows hold `normalize_name` of each column; removed and
  renamed pages lose chunks and FTS rows; `text None`
  keeps chunks; `""` → title-only chunk; a hook error rolls the scan back; re-flag moves
  rows in and out of the public table; reader still imports no other app.
- vectors (fake embedder): only missing or other-model vectors are sent, 16 per call,
  timeout 120 s; stored vectors have unit length; a chunk changed meanwhile keeps `null`; each Ollama error stops the run with its
  problem text, a later clean run clears it; `start_vectors` twice runs one thread;
  not configured → no thread; the real adapter against a local stub HTTP server
  (`http.server` on 127.0.0.1): request body, 404, 500, refused, bad reply.
- search: words OR, title weight first; diacritics matter (`linh van` ≠ `Linh văn`);
  meaning list joins and fusion order (RRF ties), query timeout 10 s; `words_only`
  reason for each case;
  empty, punctuation-only, > 200 characters; one result per page, ≤ 20, exact title
  first; anchor/`heading None`; excerpt window, `…`, no-word case.
- privacy: every combination of mode × chunk flag × page source (PUBLIC, unknown) for
  `visible_chunks`; a stale PRIVATE flag on a PUBLIC page hidden; hypothesis property:
  PUBLIC `search_pages` for any query (fake embedder) equals the result after deleting
  every PRIVATE chunk and page, `words_only` included; canary probe passes; no query
  text in logs (caplog).
- api: shape, 422 on empty/too long, PUBLIC finds PUBLIC only, CSRF as other POSTs.
- admin: PUBLIC → PIN redirect; GET shows box and status (`1 024` with a space,
  ", đang tính…" while running); walk-throughs 1–6 on a made-up vault in `tmp_path`
  with a fake embedder that maps chosen texts to chosen vectors (3: found by meaning
  only) or the stub server (4); "Chưa có chỉ mục…"; result
  links `read/<id>#h-k`; escaped fields; `<title>` "Đọc vault"; "Tính vector" message
  and not-configured error; search form on both read views with `autocomplete="off"`.

## Risks
- `math.sumprod` over 1 000 × 1 024 floats took 37 ms on the laptop (Claude,
  2026-12-16); if a real search takes > 0.5 s, report it (numpy is an ask-first item).
- Ollama on the laptop CPU: ~0.8 s per chunk (measured), so the first full run is ~13
  minutes; tests never call it (stub server or fake only).
- The daemon thread and SQLite: keep each batch's write short; never hold a transaction
  while waiting for Ollama.
- `transaction.on_commit` does not fire in plain `django_db` tests; test
  `start_vectors` directly.

## What the owner can use
Reader → **Tìm trong vault**: results by words at once after Quét lại, by meaning once
the vectors are done; **Tính vector** on the search page. Claude updates
`docs/owner-guide.md` at close.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the
canary scan covers the new endpoint; spec and code names match; one commit
`feat(assistant): chunk index and Reader search` (no push).

## Review
Round 1 (Claude, 2026-12-16) on `ebb8557`. Spec amended in the same commit as this
section (frontmatter, embedded text, one new problem text, Design, Deferred).

1. **important** — `backend/tests/canary/factory.py:200-239`,
   `backend/tests/canary/probes.py:126-137`. The canary scan never runs meaning search:
   test settings leave `OLLAMA_URL` `None`, so both assistant probes stop at
   `not_configured` and no canary chunk has a vector. Scenario: `_candidates` is later
   changed to read vectors from `Chunk.objects` instead of the visible chunks; PUBLIC
   `words_only` and order then depend on PRIVATE vectors and the canary still passes.
   Fix: in `_reader_pages`, store unit vectors (`adapters.pack`) on the PUBLIC chunk and
   on the `canary-private` chunks, the PRIVATE ones closest to the query vector; run the
   assistant probes with `OLLAMA_URL` set to a 127.0.0.1 `http.server` stub that returns
   one fixed vector (reuse the stub from `test_vectors.py`). The positive control
   (PRIVATE) must find the canary through meaning, and the differential check must hold
   with `words_only` included. Also add one stale chunk (flag PUBLIC on a
   `canary-private` page, set with `Chunk.objects.filter(...).update(...)` after
   `index_source`, removed by `delete_private`) so the temporary-table path runs in the
   canary.
2. **important** — `backend/shared/markdown/frontmatter.py:16-31`, caller
   `backend/shared/markdown/sections.py:100`. `frontmatter_text(..., empty_null=False)`
   is a boolean flag parameter that switches behaviour (`coding-principles.md` → Clean
   Code). Scenario: the next caller (slice 4 or 6) forgets the flag and index text drifts
   from display text for `key: null`. Fix (spec → Sections): two public functions over
   one private helper, `frontmatter_text` (admin, shows `null`) and `frontmatter_plain`
   (sections, null empty); keep the existing admin test and add one for
   `frontmatter_plain` with a top-level and a nested null.
3. **important** — `backend/apps/assistant/vectors.py:57-59` vs
   `backend/apps/assistant/indexing.py:54-55`. The embedded-text rule exists twice: the
   hash uses the label tuple, `embed_pending` rebuilds it from the stored joined path.
   Scenario: a page whose first heading is an empty `#` has path `("",)`; it is hashed
   as `"Map › \n\nbody"` but sent to Ollama as `"Map\n\nbody"`. Fix (spec → Chunks): one
   function in `chunking.py` that takes the stored `title`, `path` (joined string) and
   `body`; indexing joins the path first and hashes its output, `embed_pending` calls
   it with the chunk's fields. Test: the empty-heading page's `sha256` equals the
   SHA-256 of the text the fake embedder received.
4. **important** — plan test line "sections: … NFC" has no test (no decomposed input in
   `backend/tests/test_markdown_sections.py` or `apps/assistant/tests/`). Add a section
   test with `unicodedata.normalize("NFD", "Linh văn")` in a heading and body (path and
   text come out NFC), and an indexing check that the FTS row holds the NFC form, so a
   NFC query finds it.

Nits (fix in this round; each is small):
- `backend/apps/assistant/vectors.py:113-115`: an error not from Ollama (e.g. database
  busy) is shown as "Ollama báo lỗi … (mã 0)". Use the new spec text "Tính vector bị
  dừng vì lỗi trong app. Thử lại bằng nút “Tính vector”." for that branch; test with a
  fake embedder that raises a non-Ollama error.
- `backend/apps/assistant/admin.py:28`: `list_display` is dead (`get_urls` drops the
  changelist); remove it.
- `backend/apps/assistant/tests/test_admin.py`: walk-through 4 fakes `vector_status`;
  instead set `OLLAMA_URL` to the refused port, POST `vectors/`, join the `pv-vectors`
  thread, then GET the search page and check the real problem text (`testing.md`: no
  patching of our own internals). In walk-through 1, also assert the finished status
  "Vector: N / N đoạn." without "đang tính…".
- Assert `anchor: null` in the API and a result link without `#` for a `heading None`
  hit; add one sections input with three blank lines and trailing spaces.
