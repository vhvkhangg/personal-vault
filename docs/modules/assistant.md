# Assistant (`assistant`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 8 ([roadmap.md](../roadmap.md)
→ Phase 8). Requirements: [PROJECT-BRIEF.md](../PROJECT-BRIEF.md) §8 (search and RAG).
Pages and the shared parser: [reader.md](reader.md).

## Purpose
The owner asks questions about the vault and finds things in it by meaning, not only by
exact words. Everything runs on the owner's machines: text goes to the local Ollama only,
never to a cloud service. The assistant keeps one **chunk index** (a chunk, "đoạn", is
a piece of a page under one heading) with each chunk's words (FTS5, BM25)
and vector (Ollama embedding). Reader search (this slice) and RAG answers (slice 6)
both read it, so a result or a citation opens the Reader at the right heading.

## Slice 3 — chunk index and Reader search

### What the owner gets
- After every Quét lại Ideaverse, the index follows the vault: new and changed sections
  are re-cut at once, so search by words works right away; vectors for them are
  computed in the background by Ollama, so search by meaning follows a few minutes later.
- A search box in the Reader: "Tìm trong vault". The results are pages, each opened at
  its best-matching heading, with a short excerpt. Words and meaning are combined:
  `người dạy Lam Phong` finds the section "Sư phụ" of `Lam Phong` even without the word.
- Without Ollama (closed, not installed, model not pulled) search still works by words,
  and the page says why it is words only.
- Stories, films and places join the index in slice 4; answers come in slice 6.

### Privacy
- **The AI reads no NSFW entry** ([privacy.md](../privacy.md)), so nothing here takes a mode: every search, lookup
  and answer is the same with and without the PIN. An NSFW entry gets no chunk.
- `visible_chunks()` is the one starting point of every read: chunks of live entries without the mark, and of
  existing pages. A chunk left behind (its entry just marked) is outside it already.
- A left-over chunk never changes an answer, not even its order: BM25 uses statistics of the whole FTS table, so a
  search that finds a row of `assistant_words_all` outside the visible chunks copies the visible rows into a
  temporary FTS table and ranks there. Vector scores, the fusion and "words only" use visible chunks only.
- Indexing gets the page texts from the scan itself (Design), never through `api` or `admin`.
- Query words go in POST bodies, never in a URL, a `<title>` or a log. Logs carry
  source keys, counts and durations only.

### Sections (`shared/markdown/sections.py`, pure)
`page_sections(text) -> tuple[Section, ...]` with `Section(heading, path, text)`: the
same markdown-it setup as `parse_page`, so heading numbers are the Reader's `h-n`.
- A section starts at each heading and runs to the next heading of any level;
  `heading` is that heading's order (`None` for the text before the first heading).
  `path` is the plain texts of the headings that contain it, outermost first, ending
  with its own (`("Năng lực", "Linh văn")`); `()` before the first heading.
- `text` is plain text, NFC, blocks separated by one blank line, trailing spaces and
  extra blank lines removed:
  - paragraphs: inline text; a link as the Reader shows it (alias, else
    `target > heading`, else the target or heading); inline code and math as written;
    an image's alt text; inline HTML tags dropped, their text kept; line breaks kept;
  - list items: one line each, starting `- ` (any list);
  - tables: one line per row, cells joined by ` | `;
  - blockquotes and callouts: their content; a callout's `[!type]`, `+` or `-` marker
    dropped, its title kept;
  - code blocks, math blocks: their content as written; HTML blocks: their text
    (`shared.text.html_to_text`);
  - `%%` comments: absent (as in the parser); horizontal rules: nothing.
- The frontmatter, when not empty, opens the first section as `key: value` lines
  (lists joined by `, `), as the Reader's Thuộc tính, except that a null value is
  empty here (the word `null` is noise in search) while Thuộc tính shows `null`.
  `shared/markdown/frontmatter.py` holds both as two functions over one private
  helper: `frontmatter_text` (moved from `reader/admin.py`, admin) and
  `frontmatter_plain` (sections); no flag parameter.

### Chunks (`apps/assistant/chunking.py`, pure)
`chunk_page(title, sections) -> list[ChunkText]` with
`ChunkText(order, heading, path, body)`:
- one chunk per section with a non-empty `text`; a section longer than 1 500 characters
  is cut into several chunks of at most 1 500 (same `heading` and `path`): at blank
  lines first, then at line ends, then at the last space before 1 500, then hard;
- a page with no chunk (empty, only headings) gets one chunk with heading `None` and an
  empty body, so its title is still found;
- `order` 1, 2, … in the page.
- The text sent to Ollama is `"{title} › {path}\n\n{body}"`, where `path` is the
  stored path (labels joined by ` › `), without ` › …` when that stored path is empty;
  `sha256` is that text's SHA-256. One function builds it from the stored fields
  (`title`, `path`, `body`), used by both indexing (for `sha256`) and `embed_pending`
  (for Ollama), so the hash always matches the text embedded.
- Size (estimate): Ideaverse today (259 pages, ~390 KB, ~680 headings) gives about
  1 000 chunks.

### Index (models, local to each machine, not synced)
| Model | Fields | Notes |
|:-|:-|:-|
| `Chunk` | `id` UUIDv7; `number` (positive big int, unique: the FTS rowid); `page_id` (UUID, index; no foreign key: slice 4 adds entries); `source` (≤ 40); `order`; `heading` (int, null); `title`, `path`, `body` (text); `sha256` (64); `vector` (bytes, null: float32 little-endian); `vector_model` (≤ 100, blank) | Unique (`page_id`, `order`); index (`source`); `__str__` = id; verbose "đoạn" / "đoạn" |

- FTS5 table (migration, `RunSQL` as vault's): `assistant_words_all`, columns `title`, `path`, `body`, tokenizer
  `unicode61 remove_diacritics 0` (diacritics matter, as vault search), rowid =
  `Chunk.number`. It holds `shared.text.normalize_name` of each column.
- `Chunk` is `NOT_SYNCED` in `test_outbox_complete.py` ("built on each machine from its
  own copy of the vault and its own Ollama"). Backups copy it with the database
  (~5 MB with vectors, estimate); after a restore the next scan fixes it.

### Keeping the index in step
- `index_source(source_key, pages)` runs **inside the scan's transaction**, after the
  pages are written: a failure rolls the whole scan back, so index and pages never
  disagree. `pages` is every page of the source after the scan, each
  `ScannedText(page_id, title, text)`: `text` is the decoded text when the file was
  read, `""` for a page over 2 MB or not UTF-8 (title-only chunk), `None` when the
  file could not be read this time (its chunks are kept).
- For each page with a text: the wanted chunks replace the stored ones when any field
  differs (`order`, `heading`, `path`, `title`, `body`, `sha256`); a new chunk whose
  `sha256` equals a stored chunk of the same page keeps that chunk's vector and model,
  so an unchanged section is never embedded again.
- Chunks of the source whose page is not in `pages` are deleted (renamed or removed
  pages). FTS rows are written and deleted with their chunks, in the same transaction.
- After the transaction commits, the background vector run starts
  (`transaction.on_commit`).

### Vectors (Ollama, `apps/assistant/adapters.py`)
- `Embedder` Protocol: `embed(texts: list[str], *, timeout: float) -> list[list[float]]`.
  The real one POSTs `{OLLAMA_URL}/api/embed` with `{"model": EMBED_MODEL, "input":
  texts, "truncate": true}` through `urllib.request` (standard library, no new
  dependency) and reads `embeddings` (Ollama returns unit-length vectors, verified on
  Context7 2026-12-16). Errors: connection refused or timeout → `OllamaUnavailable`;
  HTTP 404 → `EmbedModelMissing`; any other non-200 → `OllamaFailed(status)`; a reply
  without one vector per text, or vectors of different lengths → `OllamaFailed(0)`.
- **Where the embedding model runs** (2026-12-21): a question or search text is embedded on
  the CPU (`query_embedder()`: the same request with `"options": {"num_gpu": 0}`), the
  index on the graphics card when there is one (`default_embedder()`, Ollama's choice).
  Measured on the desktop: one question 59 ms on the CPU against 31 ms, but the whole
  index about 340 s against 18 s; the vectors are the same (similarity ≥ 0.9999). On the
  card, `bge-m3` and `qwen3.5:9b` push each other out of the 8 GB when other apps use some
  of it, which costs 3–4 s on each question.
  Ollama answers a request without `num_gpu` with the copy already loaded, so an index run
  just after a question would stay on the CPU (measured 2026-12-21: ~15 s instead of ~0.8 s
  for 16 chunks). The background run therefore unloads the model first (`"input": []`,
  `"keep_alive": 0`) when more than one batch of 16 waits. Known limit: a question asked
  during a large run moves the rest of it to the CPU (slower, nothing is lost).
- Settings: `OLLAMA_URL` (`None` in `base` and `test`; `"http://127.0.0.1:11434"` in
  `dev` and `prod`), `EMBED_MODEL = "bge-m3"` in `base` (the final model is chosen
  with the evaluation set, slice 7). `None` → `OllamaNotConfigured`; no test calls a
  real Ollama.
- `embed_pending(*, embedder)`: takes chunks whose `vector` is null or whose
  `vector_model` differs from `EMBED_MODEL`, 16 at a time in `number` order, timeout
  120 s per batch (a cold model load on the laptop is slow, estimate), and stores each
  vector unless the chunk's `sha256` changed meanwhile (a scan ran). Stops when none is
  left or at the first error. Vectors are stored after normalising to unit length.
- `start_vectors()`: runs `embed_pending` in one daemon thread (`pv-vectors`, its own
  database connection as `sync.timer`); a second call while one runs does nothing.
  Not configured → does nothing. Started after each scan and by the button "Tính vector".
- Status (process memory, reset on restart): running or not, and the last run's
  problem text (cleared when a run ends without error). Logs: counts, durations and the
  error type only.

### Search (`apps/assistant/selectors.py`)
`search_chunks(text, *, mode, embedder) -> ChunkSearch(hits, words_only)`:
1. `normalize_name(text)`; no letter or digit, or more than 200 characters → no hits
   (the views say so before calling).
2. **Words**: the mode's FTS table, `MATCH` the query's words joined by `OR` (each
   quoted, as `vault.adapters.words_match`), restricted to visible chunks in the SQL
   before the limit, ordered by `bm25(table, 5.0, 2.0, 1.0)` (title, path, body), then
   `number`; the best 50.
3. **Meaning**: when the embedder is configured and at least one visible chunk has a
   vector of `EMBED_MODEL`: the query's vector (timeout 10 s), the dot product with every
   such visible chunk (`math.sumprod`, standard library; 1 000 × 1 024 in 37 ms on the
   laptop, measured 2026-12-16), the best 50 by score, then `number`. Any Ollama error → no meaning list,
   `words_only` set with its reason.
4. **Fusion** (reciprocal rank fusion): score = Σ 1 / (60 + rank) over the lists the
   chunk is in (rank from 1); ties by best word rank, then `number`.
- `words_only` is one of `None` (both used), `no_vectors`, `not_configured`,
  `unavailable`, `model_missing`, `failed`.

`search_pages(text, *, mode, embedder) -> PageSearch(results, words_only)` (Reader
search): each page's best chunk, in fused order, at most 20 pages; pages whose
`normalize_name(title)` equals the normalized query move to the front, in fused order.
A result: page id, title, folder, source label, `heading` (order or `None`), `path`
joined by ` › `, and an excerpt of `body`: from 60 characters before the first
occurrence of any query word in `body.casefold()` (moved to the next space), 200
characters, line breaks as spaces, `…` where cut; no word found → the first 200
characters.

### Reader search (admin)
- The read views (start and page) get a form above the tree: input `q` (label "Tìm trong
  vault", `autocomplete="off"`, `maxlength="200"`) and the button "Tìm"; POST to
  `admin/assistant/chunk/search/`.
- That view (behind the PIN like the read views until N3a; a GET shows the box and the status)
  renders the Reader layout: the tree on the left, the results in the middle, the
  status and the button "Tính vector" on the right. `<title>` "Đọc vault".
- Results: "Kết quả cho “{q}” ({n} trang)", then per result: the title linking to its
  read view at `#h-{heading}` (no anchor when `None`), the location (`Ideaverse / CORE /
  Nhân Vật`), the path when not empty, the excerpt. Every field is escaped.
- Status: "Chỉ mục: {chunks} đoạn từ {pages} trang." and "Vector: {with} / {chunks}
  đoạn." with ", đang tính…" while running; the problem text when the last run failed.
- `ChunkAdmin` is read-only and hidden from the admin index (`has_module_permission`
  False); it exists for the URLs.
- "Tính vector" (POST `admin/assistant/chunk/vectors/`) starts the run and comes back to
  the search page with "Đang tính vector ở nền. Tải lại trang để xem tiến độ."; not
  configured → the not-configured text as an error.

### API (`assistant_router`, mounted at `/api/assistant`)
| Method | Path | Answer |
|:-|:-|:-|
| POST | `/api/assistant/search` | Body `{text}` (1–200 characters, else 422) → `{results: [{page_id, title, folder, source_label, heading, anchor, path, excerpt}], words_only, note}`; `anchor` = `h-{heading}` or `null`; `note` = the words-only text or `null` |

The same with and without the PIN; answers whole (at most 20).
Schemas `AssistantSearchIn`, `AssistantHitOut`, `AssistantSearchOut` (OpenAPI names are
unique, `backend/tests/test_api.py`).

### How the owner uses it
Names are made-up; tests use a small made-up vault in a temporary folder and a fake
embedder.
1. **Lần đầu.** The owner installs Ollama and runs `ollama pull bge-m3` once (owner
   guide). Reader → **Quét lại Ideaverse** → the scan message as before. Search page
   (box empty, "Tìm"): "Chỉ mục: 1 024 đoạn từ 259 trang." "Vector: 0 / 1 024 đoạn,
   đang tính…"; later "Vector: 1 024 / 1 024 đoạn." On the laptop about 13 minutes
   (measured 2026-12-16: 16 chunks of 800 characters in 12 s on the CPU); the
   desktop's GPU is much faster (estimate).
2. **Tìm theo từ.** Type `Linh văn` → "Kết quả cho “Linh văn” (12 trang)": first
   `Linh Văn` (its title equals the query), then `Lam Phong`, "Ideaverse / CORE /
   Nhân Vật", "Năng lực › Linh văn", "…Lam Phong học linh văn từ năm mười tuổi…". Click
   → the page opens at the heading Linh văn.
3. **Tìm theo nghĩa.** Type `người dạy Lam Phong` → `Lam Phong` at "Sư phụ" ("…Bạch
   lão nhận Lam Phong làm đệ tử…") though no word matches exactly.
4. **Ollama tắt.** Search still answers, with "Chỉ tìm theo từ: không kết nối được
   Ollama. Mở Ollama rồi tìm lại." **Tính vector** → back on the page; the status shows
   "Lần tính vector gần nhất lỗi: Không kết nối được Ollama ở http://127.0.0.1:11434.
   Mở Ollama rồi bấm “Tính vector”."
5. **Sửa rồi quét lại.** The owner edits one section in Obsidian → Quét lại: that section
   is found by its new words at once; "Vector: 1 023 / 1 024 đoạn, đang tính…" for a
   moment; the other sections are not embedded again.
6. **Không có kết quả.** `Hắc Long` with no such text and no vectors → "Không tìm thấy
   trang nào. Thử từ khác." An empty box or only punctuation → "Gõ từ cần tìm."

### Texts
| Where | Text |
|:-|:-|
| App, model | "Trợ lý"; "đoạn" / "đoạn" |
| Form | label "Tìm trong vault"; button "Tìm" |
| Results | "Kết quả cho “{q}” ({n} trang)"; none → "Không tìm thấy trang nào. Thử từ khác." |
| Empty query | "Gõ từ cần tìm." |
| Too long | "Gõ ngắn hơn (tối đa 200 ký tự)." |
| No index yet | "Chưa có chỉ mục. Bấm “Quét lại Ideaverse”." |
| Status | "Chỉ mục: {chunks} đoạn từ {pages} trang."; "Vector: {with} / {chunks} đoạn." (", đang tính…" while running) |
| Last run failed | "Lần tính vector gần nhất lỗi: {problem}" |
| Problems | unavailable "Không kết nối được Ollama ở {url}. Mở Ollama rồi bấm “Tính vector”."; busy (a timeout, Phase 8 review) "Ollama trả lời chậm quá khi tính vector (đang bận hoặc đang nạp model). Bấm “Tính vector” sau ít phút để tính tiếp."; model missing "Ollama chưa có model {model}. Mở PowerShell, chạy: ollama pull {model}, rồi bấm “Tính vector”."; failed "Ollama báo lỗi khi tính vector (mã {status}). Thử lại bằng nút “Tính vector”."; not configured "Chưa đặt Ollama cho app này."; any other error (not from Ollama, e.g. the database busy) "Tính vector bị dừng vì lỗi trong app. Thử lại bằng nút “Tính vector”." |
| Button, message | "Tính vector"; "Đang tính vector ở nền. Tải lại trang để xem tiến độ." |
| Words only (`note`) | `no_vectors` "Chỉ tìm theo từ: chưa có vector. Bấm “Tính vector”."; `unavailable` "Chỉ tìm theo từ: không kết nối được Ollama. Mở Ollama rồi tìm lại."; `busy` (a timeout) "Chỉ tìm theo từ: Ollama trả lời chậm (đang bận hoặc đang nạp model). Thử lại sau ít phút."; `model_missing` "Chỉ tìm theo từ: Ollama chưa có model {model}. Mở PowerShell, chạy: ollama pull {model}"; `failed` "Chỉ tìm theo từ: Ollama báo lỗi. Thử lại sau."; `not_configured` "Chỉ tìm theo từ: chưa đặt Ollama cho app này." |

Numbers use a space as the thousands separator (`1 024`), as the scan message.

### Design
- `shared/markdown/sections.py` (`page_sections`, `Section`), `frontmatter.py`
  (`frontmatter_text`, moved); the link-text rule shared with `render.py`.
- `apps/reader/scan_hooks.py` (Registry pattern, like `vault.index_hooks`): `register`
  and the hooks list; `scan_source` calls each hook with the source key and the
  `ScannedText` list inside its transaction. `reader` still imports no other app.
- `apps/assistant/`: `apps.py` (registers `indexing.index_source` as a scan hook),
  `models.py`, `migrations/0001` (model, two FTS tables), `chunking.py`, `indexing.py`,
  `vectors.py` (`embed_pending`, `start_vectors`, status), `adapters.py` (Ollama, FTS
  rows), `selectors.py`, `schemas.py`, `api.py`, `admin.py`,
  `templates/assistant/search.html` (extends the Reader layout: `reader/read.html` gets
  a block for the middle and right columns).
- `assistant` is a cross-cutting app that may import `reader` (`selectors`, `sources`,
  `scan_hooks`) and nothing else (`test_architecture.py`); import-linter gets an
  `assistant layers` contract.
- A search reads words, chunks and vectors in one transaction so they agree; with the
  project's `IMMEDIATE` transactions it briefly holds the write lock, so it waits for a
  running scan's short write (timeout 20 s). Accepted: scans write for seconds, not
  minutes (estimate).
- No new Python dependency: HTTP through `urllib`, dot products through `math.sumprod`.
  numpy (brief §8) waits until a measured search is too slow (> 0.5 s). Measured on the
  desktop, 2026-12-21: 57 ms for 913 chunks, so not before about 8 000 (estimate).
- Owner tool: Ollama v0.40.20 or newer (GitHub releases, checked 2026-12-16: v0.40.21
  and v0.40.22 were < 2 weeks old) and the model `bge-m3` (1.2 GB); owner guide.

### Deferred
Stories, films, places in the index (slice 4); deterministic lookups (slice 5); answers,
citations, RAG scope (`CORE/`, "chưa canon" for `IDEAS/` and `SANDBOX/`, slice 6);
model choice (slice 7); CJK substring matching in chunks; highlighted words in
excerpts and a Reader search screen outside admin (Phase 9); a status API (with the
answer job's progress, slice 6); dropping chunks of a source removed from the
configuration (only Ideaverse exists; until then its rows only slow the search
through the temporary table, never leak).

Decisions (owner, 2026-12-16): Ollama and `bge-m3` on the laptop (Claude installed them
at the owner's request: Ollama 0.40.20 through winget); stories, films and places in a
slice of their own (slice 4; later slices move up by one); results include pages found
by meaning only; one result per page at its best heading, at most 20, every folder
searched, an exact title first.

## Slice 4 — stories, films and places in the chunk index

### What the owner gets
- "Tìm trong vault" also finds stories (Truyện), films (Phim) and places (Địa điểm) by
  their names, tags, details and Nhận xét, by words and by meaning:
  `truyện trọng sinh trả thù` finds a story whose Nhận xét says so, without the words.
  A result opens the entry's admin page.
- The index follows every change at once, whatever made it: an edit, a tag, the NSFW mark, the trash, a purge, or a
  change received by sync. A story marked NSFW leaves the index at the same moment, here and, after the next sync,
  on the other machine; clearing the mark brings it back.
- A button "Cập nhật chỉ mục" rebuilds the chunks of every story, film and place (after
  restoring a backup made before this slice, or when one is not found).
- A choice "Tìm trong": Tất cả (default), Trang vault, Truyện, Phim, Địa điểm (owner,
  2026-12-16), so `trọng sinh` in Truyện shows stories only.

### Which entries, which text
- Kinds indexed: `fiction.fiction`, `film.film`, `location.place`, each registered by its
  module (Registry, below). Other kinds are not indexed (Deferred).
- An entry has chunks only while it is live (not in the trash) and its module row
  exists. Its chunks' `source` is its kind and `page_id` its entry id (the field keeps
  its name: "a Reader page's or an entry's id"); `heading` is always `None`.
- The chunk title is the entry's primary name (an entry without one, which services never
  make, gets its `kind_label`). The text is the entry's **own** data
  only, never a linked entry's (an author, a cast member, "Chuyển thể từ", a series):
  the derived-data rule, as vault search sources. Reference names (country, language,
  ward, province) are shared reference data and may appear. The notes of marked chapters and
  episodes are in it, their summaries not ([work-parts.md](work-parts.md)). Typing an author's name does not find their stories (owner,
  2026-12-16): the person is found by vault search, as today.
- Two sections, then `chunk_page` as for pages (so a long Nhận xét is cut the same way):
  1. path `()`: one `Nhãn: giá trị` line per non-empty value, in this order:
     `Loại mục: {kind_label}`; `Tên khác: {other names, in name order, joined by ", "}`;
     `Tag: {tag names, as vault.internal.tag_names_of, joined by ", "}`; then the
     module's lines:
     - story: `Định dạng`, then the Work lines;
     - film: `Định dạng`, `Hình thức`, then the Work lines;
     - Work lines (`vault.selectors.work_lines(work)`, shared by both; a story's reading runs follow, "Lần đọc 1: …"): `Quốc gia`
       (name_vi), `Ngôn ngữ gốc` (name_vi), `Năm`, `Trạng thái phát hành`, `Trạng thái`
       (choice labels as stored, e.g. "Đang đọc/xem");
     - place: `Loại` (place type label), `Trạng thái`, `Địa chỉ`
       (`location.displays.address_text`), `Quốc gia`.
     Rating, favourite, progress, chapter and episode counts and coordinates stay out:
     they are filters, not text (slice 6 filters by metadata).
  2. path `("Nhận xét",)`: the review (NFC, trailing spaces trimmed); absent when empty.
     After it, each when it has text: `("Tóm tắt",)`, `("Ý tưởng để học",)`, and `("Giai đoạn", "Đại hội tông môn (chương 40 → 62)")` per stage (its line when it has no summary).
- Example: story `Kiếm Lai` (made-up) → chunk 1 body
  `Loại mục: Truyện\nTên khác: Sword Comes\nTag: HE, Tiên hiệp\nĐịnh dạng: Truyện chữ\nQuốc gia: Trung Quốc\nNăm: 2017\nTrạng thái: Đang đọc/xem`;
  chunk 2 path `Nhận xét`, body the review. Ollama gets `Kiếm Lai › Nhận xét\n\n…`.

### Privacy
- An entry marked NSFW is treated like one in the trash: the hook deletes its chunks in the transaction that marks
  it (here, by sync or by settling a conflict). Clearing the mark indexes it again; its vectors are computed anew.
- `visible_chunks()`: a chunk whose `source` is an indexed kind counts only when its `page_id` is in
  `vault.selectors.visible_entry_ids(mode=PUBLIC)`; every other chunk only when its page exists. So nothing is wrong
  even before the index step has run. The background vector pass reads the same rows: a hidden text never reaches
  the embedding model.
- Indexing reads every entry (marked and trashed too, to delete their chunks) inside vault's own index pass
  (`vault.indexing` reads through `vault.internal`); `assistant` never reads
  `vault.internal`, `api` or `admin`. Logs carry entry ids, kinds and counts only.

### Keeping the index in step
- `vault/index_hooks.py` (Registry + Observer): `register(hook)`
  and `hooks()`; `IndexedEntry(id, kind, live, nsfw, title, other_names, tags)`.
  `vault.indexing.index_entry` builds it after the search document (primary name text,
  other names in order, tag names) and calls every hook, inside the caller's
  transaction. `vault` still imports no other app.
- Every path that can change an entry's text, tags, mark or trash state already
  calls `index_entry` (create, `save_with_stamp`, tag rename and delete, sync
  `write_received`, `delete_received` of a tag).
- `assistant.indexing.index_entry_chunks(entry)` (the hook): kind not registered in
  `entry_sources` → nothing; not live, NSFW, or the module's source returns `None` → delete
  the entry's chunks; else build the sections, cut them, and save them through the same
  per-page code as `index_source` (unchanged chunks untouched, a chunk with an equal
  `sha256` keeps its vector), then `transaction.on_commit(start_vectors)`.
- Purge (local `purge_entry`, `empty_trash`, sync `delete_received`, any cascade): a
  database trigger `AFTER DELETE ON vault_entry` deletes the entry's chunks, and a
  trigger `AFTER DELETE ON assistant_chunk` deletes the chunk's row in the FTS table
  (vault's search document uses the same kind of trigger), so no delete path can leave
  a chunk or a word of a purged entry behind. `indexing._drop` then deletes chunks only.
- "Cập nhật chỉ mục" (POST `admin/assistant/chunk/reindex/`, as the
  search page; a GET → 405) calls
  `vault.services.rebuild_search_index()`, which re-runs `index_entry` (and so the hook)
  for every entry, in one transaction; `manage.py rebuild_search_index` does the same.
- Known limit: renaming a reference item (a country's Vietnamese name) changes chunk text
  only at the entry's next re-index or "Cập nhật chỉ mục" (the vault search document
  has the same limit).
- Known limit: migration `0002` adds no chunks for existing entries; on a database that
  already has stories, films or places the owner presses "Cập nhật chỉ mục" once after
  updating (owner guide). The "Chưa có chỉ mục" hint shows only when no chunk exists.

### Registry (`apps/assistant/entry_sources.py`, Pattern: Registry)
- `EntryText(lines: tuple[tuple[str, str], ...], review: str, sections: tuple[tuple[tuple[str, ...], str], ...] = ())`; a source is
  `Callable[[UUID], EntryText | None]` reading only that entry's own module row (every
  row, as vault search sources); `register(kind, source)` and `source_for(kind)`,
  `indexed_kinds()`. Fiction, film and location register in `AppConfig.ready()`
  (`apps/<module>/chunk_sources.py`), as they register vault search sources.

### Search and results
- `search_chunks` embeds the query first, outside the read transaction, then ranks
  inside it: the vector candidates are read again after the Ollama call, so a hide that
  lands during the call cannot touch the rank, the 50-chunk limit or `words_only`.
  `search_pages` becomes
  `search_vault(text, *, mode, embedder) -> VaultSearch(results, words_only)`: each page's
  or entry's best chunk, in fused order, at most 20; results whose normalized title (a
  page's title, an entry's primary name) equals the normalized query move to the front.
- A result (`SearchHit`): `kind` (`"page"` or the entry kind), `id`, `title`,
  `location` (a page: `Ideaverse / CORE / Nhân Vật` as before; an entry: its
  `kind_label`, `Truyện`), `heading`, `path`, `excerpt` (slice 3 rule).
- **Scope** (`SearchScope(StrEnum)`: `all`, `pages`, and one value per indexed kind,
  `fiction.fiction`, `film.film`, `location.place`): `search_chunks` and `search_vault`
  take `scope` keyword-only (`SearchScope.ALL` by default only at the API and form
  boundary, never in the selectors). `pages` keeps chunks whose `source` is not an
  indexed kind, a kind value keeps that kind's chunks. The scope narrows the ranked rows
  (words in the SQL before `LIMIT 50`, vectors before scoring); the stale-row check of
  `words_match` and BM25 statistics still use every visible chunk, so a scoped
  search never takes the temporary-table path because of the scope, and the scope never
  changes the order of the rows it keeps (inference: BM25 ranks against the same
  corpus).
- The form: select `scope`, label "Tìm trong", options in this order "Tất cả", "Trang
  vault", then `kind_label` of each indexed kind in registration order (Truyện, Phim,
  Địa điểm); it keeps the chosen value after a search; an unknown value shows "Tất cả"
  results (the form's default). The status counts ignore the scope.
- Admin: a page links to its read view at `#h-{heading}` as before; an entry links to
  `admin:{app_label}_{model}_change` built from its kind (as `portability` does). The
  results heading reads "Tìm thấy {n} kết quả cho “{q}”."
- Status: "Chỉ mục: {chunks} đoạn từ {pages} trang vault và {entries} truyện, phim, địa
  điểm." and the vector line as before; all counts over visible chunks.
- API `POST /api/assistant/search`: body `{text, scope}` (`scope` optional, default
  `"all"`, any other value than the enum's → 422) → `{results: [{kind, id,
  title, location, heading, anchor, path, excerpt}], words_only, note}` (replaces
  `page_id`, `folder` and `source_label`; no client uses them yet).

### Canary
- The reader and assistant probes run with and without the PIN and must give the same answer: no canary in either,
  and a normal record's own marker present (so an empty answer cannot pass). The fixtures hold left-over chunks of an
  NSFW entry, which exercises the stale-row rule.
- The Ollama stub starts only for the meaning probe (`ASSISTANT_MEANING`), so the others prove search by words.

### How the owner uses it
Names are made-up; tests use the same made-up records and a fake embedder.
1. **Tìm truyện theo nghĩa.** Truyện `Kiếm Lai` has Nhận xét "Nhân vật chính trọng sinh
   về năm mười tuổi để báo thù." Type `truyện trọng sinh trả thù` → "Tìm thấy 3 kết quả
   cho “truyện trọng sinh trả thù”." with `Kiếm Lai`, "Truyện", "Nhận xét",
   "…Nhân vật chính trọng sinh về năm mười tuổi để báo thù." Click → its admin page.
2. **Tìm theo tag.** Type `Tiên hiệp` → stories and films tagged Tiên hiệp, and
   Ideaverse pages that mention it, in one list. "Tìm trong" Phim → only the films;
   none → "Không tìm thấy kết quả nào trong Phim. Thử từ khác hoặc chọn “Tất cả”."
3. **Địa điểm.** Type `cà phê Đà Lạt` → `Quán Mây`, "Địa điểm", "Loại: Quán nước
   Trạng thái: Đã đến Địa chỉ: 12 Trần Phú, Phường Xuân Hương - Đà Lạt, Tỉnh Lâm Đồng…".
4. **Đánh dấu NSFW.** The owner ticks NSFW on `Kiếm Lai` and saves: search no longer finds it, with or without the
   PIN, and the status counts one entry fewer. Unticked → found again.
5. **Thùng rác.** Trashed → not found in any mode; restored → found again (its two
   chunks embedded again in the background).
6. **Đồng bộ.** On the desktop the owner marks `Kiếm Lai` NSFW; after the sync, search on the laptop no longer finds it.
7. **Cập nhật chỉ mục.** After restoring an old backup, stories are not found; the owner
   presses "Cập nhật chỉ mục" → "Đã cập nhật chỉ mục của truyện, phim và địa điểm.
   Vector được tính ở nền." and they are found by words at once.

### Texts
| Where | Text |
|:-|:-|
| Results | "Tìm thấy {n} kết quả cho “{q}”."; none → "Không tìm thấy kết quả nào. Thử từ khác."; none with a scope other than Tất cả → "Không tìm thấy kết quả nào trong {scope label}. Thử từ khác hoặc chọn “Tất cả”." |
| Scope | label "Tìm trong"; options "Tất cả", "Trang vault", "Truyện", "Phim", "Địa điểm" |
| No index yet | "Chưa có chỉ mục. Bấm “Quét lại Ideaverse” hoặc “Cập nhật chỉ mục”." |
| Status | "Chỉ mục: {chunks} đoạn từ {pages} trang vault và {entries} truyện, phim, địa điểm." |
| Button | "Cập nhật chỉ mục"; help under it: "Dùng khi truyện, phim hoặc địa điểm chưa tìm thấy được, ví dụ sau khi khôi phục bản sao lưu cũ." |
| Done | "Đã cập nhật chỉ mục của truyện, phim và địa điểm. Vector được tính ở nền." |
| Entry lines | labels `Loại mục`, `Tên khác`, `Tag`, `Định dạng`, `Hình thức`, `Quốc gia`, `Ngôn ngữ gốc`, `Năm`, `Trạng thái phát hành`, `Trạng thái`, `Loại`, `Địa chỉ`; section `Nhận xét` |

Other texts as slice 3.

### Design
- `vault`: `index_hooks.py` (new), `indexing.index_entry` (builds `IndexedEntry`, calls
  hooks), `internal.names_of` (texts, primary first), `selectors.visible_entry_ids`,
  `selectors.work_lines`, three `replica` paths re-index.
- `assistant`: `entry_sources.py` (new), `indexing.index_entry_chunks` (shares the
  per-page save with `index_source`), `chunking.entry_sections` (pure), `selectors`
  (`visible_chunks`, `search_vault`, `SearchHit`, `index_counts` with entries), admin
  (results, links, "Cập nhật chỉ mục"), schemas and API, migration `0002` (two
  triggers, reversible).
- `fiction`, `film`, `location`: `chunk_sources.py` and one `register` each.
- `assistant` may import `reader` and `vault` (`index_hooks`, `selectors`, `services`)
  (`test_architecture.py`: `CROSS_CUTTING_MAY_IMPORT`, `ALLOWED_NAMES` for
  `apps.vault.index_hooks` and `apps.assistant.entry_sources`); import-linter layers get
  `(index_hooks)` in vault and `(entry_sources)` in assistant.

### Deferred
Other kinds (notes, people, articles, collections) in the index; linked names (authors,
cast) in an entry's text (owner, 2026-12-16: not now); metadata filters (tags, rating, status) and RAG scope
(slice 6); a results screen outside admin (Phase 9).

Decisions (owner, 2026-12-16): a "Tìm trong" choice with Tất cả by default; linked
names (authors, cast) stay out of an entry's text.

## Slice 5 — deterministic lookups

### What the owner gets
- On every Reader page a link "Tra cứu trang này" opens a lookup for that page (a
  character, a place, a skill: any page). It shows, without Ollama and without an LLM:
  - **Xuất hiện lần đầu trong Cốt Truyện**: the chapter with the smallest number that
    links to the page or mentions its name or one of its `aliases`, opened at that
    section, with the reason ("Có liên kết tới trang này" or "Nhắc tên “Tiểu Phong”") and
    a short excerpt;
  - **Có trong {n} chương**: every such chapter, in chapter order;
  - **Có thể có trong {n} chương khác**: chapters whose only evidence could mean another
    page of the same name (2026-12-21);
  - **Trang liên quan (một bước)**: the pages it links to and the pages that link to it.
- The same answer through the API; slice 6 builds its answers on these two lookups
  (brief §8, sample questions 2 and 3: the LLM only rewrites them, with citations).
- Today the vault has no chapter yet (verified 2026-12-16: `CORE/Cốt Truyện` holds one
  index page and no page has `chapter:`), so the first appearance shows the "no chapter
  yet" text until the owner writes chapters (owner, 2026-12-16: build it now).

### Chapters
- A **chapter** is a visible page of the `ideaverse` source whose folder is
  `CORE/Cốt Truyện` or under it (compared after NFC + casefold, segment by segment) and
  whose frontmatter `chapter` is a number: its written text, trimmed, matches
  `[0-9]+(\.[0-9]+)?` (`3`, `03`, `15.5`). Chapters are ordered by that number as a
  `Decimal`, then by the page's `position`. Brief §7 → Quy ước chương; a draft chapter
  in `SANDBOX/` is not a chapter (owner, 2026-12-16).
- A page there with a `chapter` key whose value is not such a number (`Extra 2`, empty,
  a list) is **skipped** and listed, so the owner can fix it; a page there without the
  key (the index page `CỐT TRUYỆN`) is silently not a chapter.
- The page being looked up is never one of its own chapters, but it counts for "is there
  any chapter": looking up the only chapter shows the not-found text, never the
  no-chapter text (settled in review, 2026-12-16).

### Names
- The page's **names**: its title, then each `aliases` value of its frontmatter (a list:
  its string items; one string: itself; anything else ignored), in that order, as
  written (NFC, whitespace collapsed, trimmed). A name whose `normalize_name` (NFC,
  casefold, punctuation as spaces, whitespace collapsed: `shared.text`) is empty or one
  character long, or equals an earlier name's, is dropped. Matching uses the normalized
  form; the page shows the written one: "Tên dùng để tìm: Lam Phong, Tiểu Phong."
  (line absent when no name is left; links still count).
- A chapter **mentions** a name when, in one of its sections, `" " + name + " "` occurs
  in `" " + normalize_name(section text) + " "`: whole words, case and punctuation
  ignored, diacritics kept. So `Lam Phong` matches "lam phong," and "LAM PHONG", not
  "Lâm Phong" or "Lam Phongvân" (owner, 2026-12-16). A short alias can match by
  chance (`Lam`); the shown reason lets the owner check.
- A section's text is the bodies of the chapter's chunks with that `heading`, in `order`,
  joined by one space (a long section cut in several chunks is matched whole). The text
  comes from the chunk index (`visible_chunks()`), so the frontmatter lines of the
  first section count too; a page over 2 MB (title-only chunk) mentions nothing.

### First appearance
For each chapter, its **evidence** is the earliest of:
- a **link**: a link of the chapter whose resolved target is the page (any status that
  resolves it: `ok`, `ambiguous`, `missing_heading`; embeds too), in the section that
  holds the link's line (the last heading whose `line` ≤ the link's `line`; `None`
  before the first heading);
- a **mention**: the first section (in heading order) that mentions any name, and the
  first name in names order found there.
"Earliest" compares sections by heading order (`None` first); a link wins a tie. A
chapter with neither is not an appearance.

**Certain or possible** (2026-12-21). A name is **shared** when another visible Ideaverse
page also has it among its names. Evidence is only *possible* when it could mean another
page: an `ambiguous` link, a `missing_heading` link when the page's title is shared, or a
mention of a shared name. Any other evidence is *certain*. In one chapter the earliest
certain evidence is used, and possible evidence only when there is no certain one. A
chapter with certain evidence is an **appearance**; one with possible evidence only is a
**possible appearance**, listed apart and never counted as an appearance. The first
appearance is the first (certain) appearance in chapter order. A bare link with its folder
(`[[North/Star]]`) is certain for its target, and its text still mentions the shared name,
so the chapter stays possible for `South/Star` (settled in review, 2026-12-21).

An `Appearance`: chapter page id, title, `chapter` (as written, trimmed), `heading`,
`path` (that section's chunk path joined by ` › `, empty when `None` or no chunk),
`reason` (`link` or `name`), `name` (the matched name as written, for `name`; else `None`), and an
excerpt of the section text (the slice 3 excerpt rule): for `name`, around the matched
name as one phrase (its normalized form), so the excerpt shows the name the reason cites
even when a word of another name (`Phong` in "Phong cảnh…") comes earlier; for `link`,
with the names' words; nothing found → its first 200 characters (settled in review,
2026-12-16).

### Related pages (one step)
`related_pages(page, *, mode)` (reader selector): every other visible page that the page
links to (resolved links) or that links to it, once each, with `direction`: `out`,
`in` or `both`; ordered by `position`, then id. A link counts only when both its pages
are visible (the backlinks rule). Chapters are included like any page (owner,
2026-12-16).

### Visibility (fail-closed)
- The page is resolved through `reader.selectors.get_page(page_id)`: gone → 404 (API) or the Reader's "Không có
  trang này nữa…" (admin). Pages are never NSFW; section texts come from `visible_chunks()`.
- One read transaction, so pages, links and chunks agree (as search).
- No query text: the page id is a UUID in the URL path. Logs carry the page id and
  counts only.

### Lookup page (admin)
- `admin/assistant/chunk/lookup/<uuid:page_id>/` (GET; opens as the search
  page does), in the Reader layout (tree on the left, the answer in
  the middle), `<title>` "Đọc vault". The Reader page's right column gets the link "Tra
  cứu trang này" above Mục lục.
- Middle: the location and "Tra cứu: {title}" (the title links back to the page), "Tên
  dùng để tìm: …", then these sections:
  1. "Xuất hiện lần đầu trong Cốt Truyện": "Chương {chapter} · {title}" linking to the
     chapter's read view at `#h-{heading}` (no anchor when `None`), the path when not
     empty, the reason, the excerpt. No chapter in the vault → the no-chapter text; no
     appearance → the not-found text.
  2. "Có trong {n} chương": "Chương {chapter} · {title}" per appearance, each linking
     like the first; absent when none.
  3. "Có thể có trong {n} chương khác": per possible appearance, linked the same way, with
     its reason, then the hint; absent when none.
  4. "Trang liên quan (một bước): {n} trang": per page, its title (link to its read
     view), its location, and the direction text; none → "Không có trang liên quan."
  Then the skipped pages when any: "{n} trang trong CORE/Cốt Truyện có chapter không phải
  số nên không được tính:" and their titles as links.
- Every field is escaped.

### API
| Method | Path | Answer |
|:-|:-|:-|
| GET | `/api/assistant/pages/{page_id}/lookup` | `{names, first, appearances, possible, has_chapters, skipped: [{id, title}], related: [{page_id, title, location, direction}]}`; `first`, each appearance and each of `possible` `{page_id, title, chapter, heading, anchor, path, reason, name, excerpt}`; hidden or unknown page → 404 `{detail}` (the Reader's) |

The same with and without the PIN. Schemas `LookupOut`,
`AppearanceOut`, `RelatedPageOut`, `PageRefOut` (OpenAPI names unique).

### How the owner uses it
Names are made-up; tests use a small made-up vault in a temporary folder.
1. **Xuất hiện lần đầu.** `CORE/Cốt Truyện/Chương 1.md` (`chapter: 1`) does not name Lam
   Phong; `Chương 2.md` (`chapter: 2`) says "…cậu bé tên Tiểu Phong bước vào…" under
   "Gặp gỡ"; `Chương 3.md` links `[[Lam Phong]]`. `Lam Phong.md` has
   `aliases: [Tiểu Phong]`. Reader → `Lam Phong` → **Tra cứu trang này** → "Tên dùng để
   tìm: Lam Phong, Tiểu Phong." "Xuất hiện lần đầu trong Cốt Truyện: Chương 2 · Chương
   2", "Gặp gỡ", "Nhắc tên “Tiểu Phong”", "…cậu bé tên Tiểu Phong bước vào…". Click →
   Chương 2 opens at Gặp gỡ. "Có trong 2 chương: Chương 2 · Chương 2, Chương 3 · Chương 3".
2. **Chương lẻ.** `Chương 2.5.md` with `chapter: 2.5` sorts between 2 and 3; one with
   `chapter: Ngoại truyện` is listed under the skipped pages.
3. **Trang liên quan.** `Lam Phong` links to `Linh Văn` and `Bạch Lão`; `Bạch Lão` links
   back; `Chương 3` links to it → "Trang liên quan (một bước): 3 trang": `Bạch Lão`
   "hai chiều", `Chương 3` "liên kết về trang này", `Linh Văn` "trang này liên kết tới".
4. **Chưa có chương.** Today's vault → "Chưa có chương nào. Tạo trang trong CORE/Cốt
   Truyện có thuộc tính chapter là số (ví dụ chapter: 3), rồi bấm “Quét lại Ideaverse”."
5. **API.** `GET /api/assistant/pages/{id}/lookup` → the same answer.

### Texts
| Where | Text |
|:-|:-|
| Reader page link | "Tra cứu trang này" |
| Heading | "Tra cứu: {title}" |
| Names | "Tên dùng để tìm: {names joined by ", "}." |
| First | "Xuất hiện lần đầu trong Cốt Truyện"; item "Chương {chapter} · {title}" |
| Reasons | `link` "Có liên kết tới trang này"; `name` "Nhắc tên “{name}”" |
| No chapter | "Chưa có chương nào. Tạo trang trong CORE/Cốt Truyện có thuộc tính chapter là số (ví dụ chapter: 3), rồi bấm “Quét lại Ideaverse”." |
| Not found | "Chưa thấy trang này trong chương nào. Một chương được tính khi có liên kết tới trang này, hoặc nhắc tên trang hay một tên trong aliases của nó." |
| All | "Có trong {n} chương" |
| Not found, some possible | "Chưa chắc trang này có trong chương nào: xem các chương có thể ở dưới." (instead of Not found) |
| Possible | "Có thể có trong {n} chương khác"; hint "Tên này có ở nhiều trang nên chưa rõ chương nói tới trang nào. Để chắc chắn, ghi link kèm thư mục, ví dụ [[Nhân Vật/Lam Phong]]." |
| Possible reasons | `link` "Có liên kết tới một tên mà nhiều trang cùng có"; `name` "Nhắc tên “{name}”, tên này nhiều trang cùng có" |
| Related | "Trang liên quan (một bước): {n} trang"; `out` "trang này liên kết tới"; `in` "liên kết về trang này"; `both` "hai chiều"; none "Không có trang liên quan." |
| Skipped | "{n} trang trong CORE/Cốt Truyện có chapter không phải số nên không được tính:" |

### Design
- `reader.sources.location_of(source_key, folder)` (`Ideaverse / CORE / Nhân Vật`), now
  used by the Reader page, search results and the lookup (one rule, three callers).
- `reader.selectors`: `related_pages(page, *, mode) -> list[RelatedPage]` and
  `link_sections(page, *, mode) -> dict[UUID, list[LinkSection]]` (for each visible page
  that links to `page`, the section of its first such link of each link status).
- `assistant/lookups.py` (new, selector layer above `selectors`: import-linter
  `"(lookups)"` between `"(indexing) : (vectors)"` and `"selectors"`):
  `lookup_page(page_id, *, mode) -> PageLookup`; pure helpers `chapter_number`,
  `page_names`, `mentioned_name`.
- `selectors._excerpt` becomes `excerpt` (used by both).
- `admin.ChunkAdmin.lookup_view`, `templates/assistant/lookup.html` (extends
  `reader/read.html`, block `reader_main`); `reader/read.html` gets the link.
- `api.py`, `schemas.py`: the endpoint.

Known limit: a mention is matched on normalized text, but the excerpt looks for the
normalized name in the raw text; a name written with punctuation or extra spaces in the
chapter (`Tiểu-Phong`, `LAM—PHONG`) or an alias with punctuation (`Bạch Lão (sư phụ)`)
is still counted, while its excerpt falls back to the first 200 characters (review,
2026-12-16).

### Deferred
Answers in words and citations (slice 6); lookups for stories, films and places; a
chapter's characters list (the reverse lookup); chapters outside `CORE/Cốt Truyện`; an
excerpt that finds a name written with punctuation (Known limit above).

Decisions (owner, 2026-12-16): build the lookups now, before the first chapter exists;
chapters only in `CORE/Cốt Truyện`; names match as whole words, case and punctuation
ignored, diacritics kept; related pages include chapters.

## Slice 6 — answers with progress and citations

### What the owner gets
- A page **Hỏi trợ lý**: the owner types a question in Vietnamese, presses "Hỏi", and
  watches the answer being written: the step it is at, the time so far, the text as it
  comes. Every sentence ends with numbered citations (`[1]`, `[2]`) that open the
  Reader at the right heading (or a story's, film's or place's admin page); the list
  "Nguồn" below shows every source the assistant read.
- On every Reader page and lookup page, a link **Hỏi về trang này**: the question is
  then about that page ("nhân vật này xuất hiện lần đầu ở chương nào?", "cho tôi thông
  tin của nhân vật này"); the answer reads the page, its first appearance in Cốt
  Truyện (slice 5) and the pages one link away (brief §8, sample questions 2 and 3).
- A question that names tags (`truyện HE, 1v1, cổ trang`) reads only stories, films
  and places that have all of them, and says so (brief §8, sample question 1).
- Everything runs on the local Ollama; nothing leaves the machine. The model answers only
  from the sources and says "Không tìm thấy trong nguồn." when they do not hold the
  answer (brief §8: it must not answer from what it knows of Overlord).
- A button **Dừng**; a hard stop at 15 minutes (brief §8). The last 20 questions and
  answers stay until the app closes (owner, 2026-12-16): nothing is saved, synced or
  backed up.

### What the assistant reads (RAG scope)
Brief §8 → Phạm vi lập chỉ mục:
- Ideaverse pages under `CORE/` (canon) and under `IDEAS/` or `SANDBOX/` (marked
  **chưa canon**); every other Ideaverse page (`REFERENCE/`, `DOCS/`, `TEMPLATES/`,
  pages at the root such as `AGENTS.md`) is never read for an answer, though Reader search
  still finds it. The first folder segment decides, compared after NFC + casefold
  (`core`, `ideas`, `sandbox`). Pages of any other source (none yet): all, canon.
- Stories, films and places (slice 4 chunks): all, canon.
- `canon_of(source_key, folder) -> Canon | None` (`Canon(StrEnum)`: `canon`,
  `not_canon`; `None` = not read) is the one rule; a page asked about by
  "Hỏi về trang này" is read whatever its folder, with its `canon_of` label (`None` →
  `not_canon`).

### Sources (`apps/assistant/retrieval.py`, selector layer above `lookups`)
`gather_sources(question, *, mode, scope, page_id, embedder) -> Gathered(sources, facts,
tags, words_only)`. A **source** is one chunk: `Source(number, kind, id, title,
location, heading, path, body, canon)` (`kind` `"page"` or the entry kind, as
`SearchHit`), numbered 1, 2, … in the order chosen. At most **8 sources** (8 × 1 500
characters at most, so the prompt stays within the model's context; slice 7 measures).
Chunks with an empty body are never sources.

**Ranking** reuses the search: `selectors.rank_chunks(query, *, mode, candidates,
vector) -> ChunkSearch` is the body of today's `_rank_chunks` with the candidate chunks
passed in (search passes `_scoped(visible_chunks, scope)`; nothing else changes for
search). The question is normalized (`normalize_name`) and embedded once, outside the
read transaction, with a 120-second timeout (a cold model on the laptop, estimate);
words-only reasons as search (`WordsOnly`).

**A question without a page** (`page_id` `None`):
1. Candidates: `visible_chunks()` whose page `canon_of` is not `None` (pages) or
   whose kind is indexed (entries), narrowed by `scope` (`SearchScope`, slice 4 rule).
2. **Tags**: the visible tags (`vault.selectors.list_tag_groups(mode=PUBLIC)`) whose
   `normalize_name(name)` is at least 2 characters and occurs as whole words in the
   normalized question (`" " + tag + " "` in `" " + question + " "`, the slice 5 name
   rule). When any is found, entry candidates are only entries that have all of them
   (`vault.selectors.list_entries(mode=PUBLIC, tag_ids=…)`, AND); page candidates stay (a
   worldbuilding page may share a word with a tag; "Hỏi về: Truyện" leaves pages out).
   On by itself (owner, 2026-12-16). `tags` lists their names in the
   order found in the question. A tag used only by
   NSFW entries never matches: it neither filters nor shows. Tags are unique only within a group:
   visible tags with the same normalized name count as one requirement, met by an entry
   that has any of them, and the name is listed once (review, 2026-12-17). Known limit:
   whole words need spaces, so a Chinese tag inside unspaced Chinese text does not match
   (the slice 5 name rule).
3. The first 8 chunks in fused order.

**A question about a page** (`page_id` set; `scope` and tags are ignored, `tags` empty):
1. The page through `lookup_page(page_id)` (slice 5). Asking checks the page
   first (`reader.selectors.get_page`): hidden or gone → 404 (API) or the plain form
   with "Không có trang này nữa. Hỏi chung hoặc chọn trang khác." (admin). A page
   hidden between the ask and this step → the job ends `no_sources`.
2. Candidates: the visible chunks of the page, of the first appearance's chapter
   section (chunks with that `heading`), and of the related pages whose `canon_of` is
   not `None`; ranked once by the question.
3. Chosen in this order until 8: the first appearance's section chunks (at most 2, in
   `order`); the page's chunks in fused order, filled up to 5 with its other chunks in
   `order` when fewer rank (a question such as "cho tôi thông tin của nhân vật này"
   shares no word with the page; settled in the build, 2026-12-17); then the related pages'
   chunks in fused order.
4. `facts`: the lookup as plain lines (Texts → Facts), citing the first appearance's
   source number.

Everything is read in one transaction (as search), so chunks, pages and lookup agree.

### The job (`apps/assistant/answers.py`, top layer with `vectors`)
- An `AnswerJob` lives in process memory (Pattern: the same background-thread shape as
  `vectors`): `id` (UUIDv7), `question`,
  `scope`, `page_id`, `page_title`, `created`, `state`, `sources`, `facts`, `tags`,
  `words_only`, `text` (what the model has written so far), `problem`, `finished`.
  Nothing is written to the database; nothing is synced or backed up.
- **One question at a time** (one local Ollama): `start_answer(…)` raises `AnswerBusy`
  while a job runs. The store keeps the newest 20 jobs; starting a 21st drops the oldest one,
  always finished, as only one runs.
- `state` (`AnswerState(StrEnum)`): `searching` → `writing` → one of `done`,
  `no_sources` (no source found: Ollama is not called), `failed`, `stopped`,
  `timed_out`.
- A daemon thread (`pv-answer`, its own database connection as `vectors`) runs
  `run_answer(job, *, embedder, writer)`: gather the sources (`searching`), then build
  the prompt and stream the model's text into `job.text` (`writing`). `run_answer` is
  plain and synchronous so tests call it directly; tests and the canary replace the
  function that starts the thread with one that runs the job at once.
- **Dừng** (`stop_answer`) and the **15-minute deadline** (from `created`) take effect
  within 2 seconds, even while Ollama has not sent its first word: the writer holds its
  own `http.client.HTTPConnection` and the stop (or a `threading.Timer` at the
  deadline) shuts its socket down (`socket.SHUT_RDWR`); the read then fails and the job
  ends `stopped` or `timed_out`, keeping what was written. Ollama stops working on a
  request whose connection closed (inference). Stopping a finished job changes nothing.
- An answer with no text left after `parse_answer` ends `failed` ("Ollama không viết
  gì. Hỏi lại sau.").
- Any error ends the job `failed` with its problem text (Texts); the sources found stay
  on the page, so the owner can still open them. Logs: job id, state, source count,
  durations and Ollama's `prompt_eval_count` and `eval_count` (numbers for slice 7);
  never the question, the text or a title.

### The writer (Ollama chat, `apps/assistant/adapters.py`)
- `AnswerWriter` Protocol: `write(messages: list[ChatMessage], *, on_text:
  Callable[[str], None], cancel: Cancel) -> WriteStats`. The real one checks the loopback
  rule of `OllamaEmbedder`, then POSTs `{OLLAMA_URL}/api/chat` with `{"model":
  ANSWER_MODEL, "messages": …, "stream": true, "think": false, "options":
  {"temperature": 0.2, "num_ctx": 6144, "num_predict": 1024}}` (verified on Context7
  2026-12-16: `think` false turns thinking off; `num_ctx`, `num_predict`,
  `temperature` are request options) and reads one JSON object per line: each
  `message.content` goes to `on_text`; the last (`done: true`) gives the counts.
- **Context size** (2026-12-21): 6144 tokens, down from 12288. Measured on the desktop
  with `qwen3.5:9b`: the whole model then fits the graphics card (100 % against 88 %), 55
  tokens a second against 40, a follow-up question 2.4 s against 4.8 s. The prompt is kept
  within it (Prompt → Size), so nothing is cut silently.
- Errors as the embedder: refused or timeout → `OllamaUnavailable`; HTTP 404 →
  `AnswerModelMissing`; other non-200 → `OllamaFailed(status)`; a line that is not JSON,
  or an object with `error` (Ollama reports errors mid-stream that way) →
  `OllamaFailed(0)`. A socket shut down by `cancel` → `AnswerCancelled`.
- Settings: `ANSWER_MODEL` in `base` (`qwen3.5:4b` since slice 7b, chosen by the
  evaluation, slice 7 → Results); `OLLAMA_URL` as slice 3 (`None` in `test`).
  `default_writer()` returns `UnconfiguredWriter` (raises `OllamaNotConfigured`) when
  `OLLAMA_URL` is `None`.
- No new dependency: `http.client`, `json`, `socket`, `threading` (standard library).

### Prompt (`apps/assistant/prompts.py`, pure)
- `build_messages(question, sources, facts) -> list[ChatMessage]`: one `system` message
  (Texts → System prompt) and one `user` message:
  `Nguồn:\n\n[1] {title} › {path} — {location}{, chưa canon}\n{body}\n\n[2] …` (` › {path}`
  absent when the path is empty), then `\n\nDữ kiện tra cứu:\n- …` when `facts` is not
  empty, then `\n\nCâu hỏi: {question}`.
- **Size** (2026-12-21): the user message weighs at most 12 500, where a character counts
  1, or 3 from U+2E80 up (Chinese, Japanese and Korean text, about one token a character).
  The 8 longest pieces of the vault weigh 11 945 and take 4 284 tokens, so this leaves
  room for the system prompt and the 1024 tokens of the answer. Too heavy: the last
  sources are left out one by one, but never the first; still too heavy: the last fact
  lines too. A source left out is not shown or cited, as if it had not been chosen. A
  first source too heavy by itself is kept whole (rare: a long piece all in Chinese).
- `parse_answer(text, count) -> AnswerText`: removes every `<think>…</think>` block
  (some models write one even with thinking off); finds citation marks `[n]` and
  `[n, m, …]` (spaces optional); a number outside 1…`count` is dropped from its mark, a
  mark left empty is removed; returns the text cut into plain parts and citation
  parts, and the cited numbers. Text is never interpreted as markdown or HTML: the
  page escapes it and keeps line breaks.

### Visibility (fail-closed)
- Sources come only from `visible_chunks()`; tags and entries are read as PUBLIC, whatever the request's mode.
- Reading a job (page, part, API) checks its sources again: every page or entry behind it (sources, facts, related
  pages) must still exist and carry no NSFW mark, its tags must still be visible, and no source chunk may have
  changed since (another `sha256`): the text may quote what is hidden or gone now. Otherwise the job is "not found"
  (404), like an unknown id, with the PIN too. "Câu hỏi gần đây" lists only readable jobs.
- The question goes in a POST body only; URLs carry the job id (and `?page=<uuid>`
  or `?from=<job uuid>` on the ask page); `<title>` is "Đọc vault". Question, answer and titles are never
  logged. Responses are `no-store` (middleware).
- Polling (the answer part, the API GET) sends `X-PV-Passive: 1`, so a running answer
  never keeps PRIVATE mode open.

### Admin pages
- **Hỏi trợ lý** `admin/assistant/chunk/ask/` (GET form, POST asks): textarea
  `question` (label "Câu hỏi", `maxlength="500"`, `autocomplete="off"`, 3 rows,
  placeholder "Ví dụ: Lam Phong học linh văn từ ai?"), select `scope` "Hỏi về" (the
  slice 4 options), button "Hỏi". With `?page=<uuid>` of a visible page: no select, the
  line "Hỏi về trang: {title}" (title links to the page) and a link "Hỏi chung" to the
  plain form; a hidden or unknown page → the plain form, which then asks a question
  without a page (its form posts to `ask/`, never back to the stale `?page=`). Under
  the form, "Câu hỏi gần đây": per job, newest first, its question (first 100 characters, `…` when cut), its
  short state and its ask time (`HH:MM`, local time), linking to its answer; none →
  nothing.
- POST: empty or no letter → "Gõ câu hỏi."; over 500 characters → "Gõ ngắn hơn (tối
  đa 500 ký tự)."; busy → the busy text; each keeps the typed question. Otherwise it
  starts the job and redirects to its answer page.
- **Answer** `admin/assistant/chunk/answer/<uuid>/` (GET), in the Reader layout (tree
  left, answer middle): the question; "Hỏi về trang: {title}" when it has a page; the
  tags line when `tags`; the words-only note when set; then the **part**: the state line,
  the answer text with each citation number as a link to its source, and "Nguồn" (every
  source in number order: `[n]` title linking to its place, the path, the location,
  "chưa canon" when so, and "(không trích)" when the answer does not cite it). While
  running: the button "Dừng" (POST `answer/<uuid>/stop/`, back to the answer page)
  and, inside `<noscript>`, "Tải lại trang để xem tiến độ."; at the end, "Hỏi câu
  khác" (to the ask page, keeping `?page=` when it had one).
- `admin/assistant/chunk/answer/<uuid>/part/` (GET) renders only the part (one
  template, included by the page). `static/assistant/answer.js` fetches it every 2
  seconds with `X-PV-Passive: 1` while the part says it is running, and replaces it;
  a reply that is not 200 or was redirected (PIN locked) reloads the page instead.
- Unknown, dropped or not readable → 404 with the gone text (Texts) and a link "Hỏi
  trợ lý".
- Links: the Reader page and the lookup page get "Hỏi về trang này" (to `ask/?page=…`)
  under "Tra cứu trang này"; the search page gets "Hỏi trợ lý".

### API (the same with and without the PIN)
| Method | Path | Answer |
|:-|:-|:-|
| POST | `/api/assistant/answers` | Body `{question, scope, page_id}` (`question` 1–500 characters with a letter or digit, else 422; `scope` optional, default `"all"`; `page_id` optional) → 202 `AnswerOut`; busy → 409 `{detail}` (the busy text); `page_id` hidden or unknown → 404 `{detail}` (the Reader's) |
| GET | `/api/assistant/answers` | `[{id, question, state, created}]` readable now, newest first |
| GET | `/api/assistant/answers/{id}` | `AnswerOut`; not readable → 404 `{detail}` |
| POST | `/api/assistant/answers/{id}/stop` | `AnswerOut` after the stop; not readable → 404 |

`AnswerOut`: `{id, question, scope, page_id, state, state_text, elapsed_seconds, text,
citations: [{number, kind, id, title, location, heading, anchor, path, canon, cited}],
tags, words_only, note, problem}`; `text` is the answer after `parse_answer` with marks
kept as `[n]`. Schemas `AnswerAskIn`, `AnswerOut`, `AnswerSourceOut`, `AnswerListOut`
(OpenAPI names unique).

### Canary
- The Ollama stub answers `/api/chat` by streaming back the user message it received (the
  fake writer that echoes its context, `docs/privacy.md` → How it is tested).
- A probe `ASSISTANT_ANSWER` asks with the canary as the question (no page, scope `all`) and with `page_id` of a
  page, runs the job at once, and reads `GET /api/assistant/answers/{id}`: no canary in the answer, citations, tags
  or list, with and without the PIN. An answer whose source is then marked NSFW answers 404 in both.

### How the owner uses it
Names are made-up; tests use a small made-up vault, made-up records, a fake embedder and
a fake writer.
1. **Hỏi chung.** Hỏi trợ lý → `Lam Phong học linh văn từ ai?` → Hỏi. "Đang tìm
   nguồn…", then "Đang chờ Ollama đọc 8 nguồn (lần đầu nạp model có thể mất vài
   phút)…", then the text grows: "Lam Phong học linh văn từ Bạch Lão [1], từ năm mười
   tuổi [2]." "Xong sau 2 phút 40 giây." Nguồn: "[1] Lam Phong › Sư phụ — Ideaverse /
   CORE / Nhân Vật", "[2] Lam Phong › Năng lực › Linh văn — …", "[3] Bạch Lão — … 
   (không trích)". Click [1] → Lam Phong opens at Sư phụ.
2. **Hỏi về trang.** Reader → `Lam Phong` → Hỏi về trang này → "Hỏi về trang: Lam
   Phong" → `Nhân vật này xuất hiện lần đầu ở chương nào?` → "Lam Phong xuất hiện lần
   đầu ở Chương 2, khi được gọi là Tiểu Phong [1]." [1] opens Chương 2 at Gặp gỡ.
3. **Lọc theo tag.** Hỏi về: Truyện → `Tìm 1 bộ truyện HE, 1v1, cổ trang` → "Chỉ dùng
   truyện, phim, địa điểm có đủ tag: HE, 1v1, Cổ trang." and an answer that names
   `Phượng Hoàng Lệnh` [1] from its Nhận xét.
4. **Chưa canon.** `Hắc Long có phải con của Bạch Lão không?` where only
   `IDEAS/Hắc Long` says so → the answer says it is an idea not yet canon [1]; source
   [1] shows "chưa canon".
5. **Không có trong nguồn.** `Ainz Ooal Gown mạnh cỡ nào?` with nothing about it →
   "Không tìm thấy trong nguồn." (the model must not answer from Overlord).
6. **Dừng.** The owner presses Dừng after 20 seconds → "Đã dừng theo yêu cầu." with the
   text written so far and the sources.
7. **Ollama tắt.** → "Không kết nối được Ollama ở http://127.0.0.1:11434. Mở Ollama rồi
   hỏi lại." with the sources found by words.
8. **Đang bận.** A second question while the first runs → "Trợ lý đang trả lời một câu
   hỏi khác. Chờ xong hoặc bấm “Dừng” ở câu đó rồi hỏi lại."
9. **NSFW.** The owner asks about `Kiếm Lai` (NSFW), with the PIN entered or not: no source comes from it.

### Texts
| Where | Text |
|:-|:-|
| Page, links | "Hỏi trợ lý"; "Hỏi về trang này"; "Hỏi chung"; "Hỏi câu khác" |
| Form | label "Câu hỏi"; placeholder "Ví dụ: Lam Phong học linh văn từ ai?"; label "Hỏi về"; button "Hỏi"; "Hỏi về trang: {title}" |
| Form errors | "Gõ câu hỏi."; "Gõ ngắn hơn (tối đa 500 ký tự)." |
| Busy | "Trợ lý đang trả lời một câu hỏi khác. Chờ xong hoặc bấm “Dừng” ở câu đó rồi hỏi lại." |
| Recent | "Câu hỏi gần đây"; short states `searching` "Đang tìm nguồn", `writing` "Đang viết", `done` "Xong", `no_sources` "Không có nguồn", `failed` "Lỗi", `stopped` "Đã dừng", `timed_out` "Quá 15 phút" |
| Page gone at ask | "Không có trang này nữa. Hỏi chung hoặc chọn trang khác." |
| States | `searching` "Đang tìm nguồn…"; `writing` before any text "Đang chờ Ollama đọc {n} nguồn (lần đầu nạp model có thể mất vài phút)…", after "Đang viết câu trả lời…"; each followed by " Đã chạy {elapsed}."; `done` "Xong sau {elapsed}."; `no_sources` "Không tìm thấy nguồn nào cho câu hỏi này. Thử hỏi cách khác." (scope other than Tất cả: "… Thử hỏi cách khác hoặc chọn “Tất cả”."); `stopped` "Đã dừng theo yêu cầu."; `timed_out` "Đã dừng sau 15 phút vì quá lâu. Phần đã viết và các nguồn vẫn ở dưới." |
| Elapsed | "{s} giây" under a minute, else "{m} phút {s} giây" |
| Failed | not configured "Chưa đặt Ollama cho app này."; unavailable "Không kết nối được Ollama ở {url}. Mở Ollama rồi hỏi lại."; busy (a timeout) "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Hỏi lại sau ít phút."; model missing "Ollama chưa có model {model}. Mở PowerShell, chạy: ollama pull {model}, rồi hỏi lại."; Ollama error "Ollama báo lỗi khi viết câu trả lời (mã {status}). Hỏi lại sau."; no text "Ollama không viết gì. Hỏi lại sau."; other "Trả lời bị dừng vì lỗi trong app. Hỏi lại sau." |
| Tags | "Chỉ dùng truyện, phim, địa điểm có đủ tag: {tags joined by ", "}." |
| Sources | heading "Nguồn"; "chưa canon"; "(không trích)" |
| Gone | "Không còn câu trả lời này. Câu trả lời chỉ được giữ đến khi tắt app, và ẩn đi khi một nguồn của nó thay đổi." |
| No JS | "Tải lại trang để xem tiến độ." |
| Button | "Dừng" |
| Facts | "{title} xuất hiện lần đầu trong Cốt Truyện ở Chương {chapter}, mục “{path}” [{n}]." (", mục “{path}”" absent when the path is empty); "Có trong {k} chương: Chương {a}, Chương {b}…"; "Chưa thấy {title} trong chương nào." (none possible either); "Có thể {title} có trong {k} chương khác, chưa chắc vì tên này có ở nhiều trang: Chương {a}, Chương {b}…." (after the first two, or alone; absent when none); "Cốt Truyện chưa có chương nào, nên chưa biết {title} xuất hiện lần đầu ở chương nào." (slice 7b); "Trang liên quan một bước: {titles joined by ", "}." (absent when none) |
| System prompt | "Bạn là trợ lý đọc kho ghi chú cá nhân của tôi. Chỉ trả lời bằng thông tin trong các nguồn được đánh số và phần “Dữ kiện tra cứu” bên dưới; không dùng hiểu biết riêng, kể cả về Overlord hay về truyện, phim có thật. Sau mỗi ý, ghi số nguồn trong ngoặc vuông, ví dụ [2]. Nguồn ghi “chưa canon” là ý tưởng chưa chốt: nếu dùng thì nói rõ là chưa canon. Nếu các nguồn không đủ để trả lời, chỉ viết: Không tìm thấy trong nguồn. Trả lời bằng tiếng Việt, ngắn gọn, văn bản thường, không dùng markdown." |

The words-only notes are slice 3's.

### Design
- `adapters.py`: `ChatMessage`, `Cancel`, `WriteStats`, `AnswerWriter`, `OllamaWriter`,
  `UnconfiguredWriter`, `default_writer`, `AnswerModelMissing`, `AnswerCancelled`.
- `prompts.py` (pure, layer with `chunking`): `Canon`, `canon_of`, `build_messages`,
  `parse_answer`.
- `selectors.py`: `rank_chunks` (from `_rank_chunks`) and `query_vector` (from
  `_query_vector`, with the candidates and the timeout as parameters).
- `retrieval.py` (new layer between `lookups` and `(indexing) : (vectors)`):
  `gather_sources`, `Source`, `Gathered`.
- `answers.py` (with `indexing` and `vectors`: `"(indexing) : (vectors) : (answers)"`):
  the job store, `start_answer`, `get_answer`, `stop_answer`, `recent_answers`,
  `run_answer`, `AnswerBusy`, `AnswerState`, state texts.
- `admin.py`: `ask_view`, `answer_view`, `answer_part_view`, `stop_view`; templates
  `assistant/ask.html`, `assistant/answer.html`, `assistant/answer_part.html`;
  `static/assistant/answer.js`; links in `reader/read.html`, `assistant/lookup.html`,
  `assistant/search.html`.
- `api.py`, `schemas.py`: the four endpoints.
- Settings `ANSWER_MODEL`. Owner tool: the answer model, pulled once per machine with
  `ollama pull` (owner guide; which model: slice 7 → Results).

### Deferred
Model choice, prompt tuning and measured times (slice 7, with the evaluation set);
filters by rating, status or year; follow-up questions in one conversation; answers
saved across restarts (owner, 2026-12-16: not now); a canary probe whose question
names a tag of NSFW entries only (the tag path is covered by unit tests only, review 2026-12-17); one
422 shape for schema errors too (a bad `scope` or a missing `question` still answers
ninja's list `detail`; only `question_message` texts are `{detail: str}`); a status API for the index and vectors
(Phase 9, when a client needs it); an answer screen outside admin (Phase 9).

Decisions (owner, 2026-12-16): answers kept in memory only, the newest 20 (of each mode since
the Phase 8 review), until the app closes; the answer model chosen by slice 7; tags named in a question filter stories, films and places by
themselves, pages stay; one question at a time, the busy text shown in either mode.

## Slice 7 — evaluation set and model choice

### What the owner gets
- Better answers and search on each machine: the embedding model and the answer model
  are chosen by measurement on about 25 Vietnamese questions about the owner's own
  vault (brief §8), not by guess; the measured times are written here.
- Each machine can use its own answer model (the desktop's GPU runs a bigger one): one
  line in `.env`, `PV_ANSWER_MODEL=…`; without it the laptop's choice is used.
- A command that re-runs the questions when a new model comes out, so a later change is
  measured the same way. The owner never has to run it (Claude does), but can.

### Steps of this slice
1. Spec (this section), owner decisions.
2. Codex builds the evaluation command and the per-machine settings (plan `8-7`;
   reviewed in 2 rounds, 2026-12-17).
3. Meanwhile Claude writes the question file and the made-up catalogue (below); the owner
   checks the expected answers.
4. After review, Claude pulls the candidate models, runs the
   evaluation on the laptop, chooses by the rules below, writes the results here and in
   `docs/tech-stack.md`, and hands Codex a short follow-up plan (`8-7b`) for the new
   defaults and any prompt change. Unchosen models are removed (`ollama rm`).

### The question file (outside the repo)
The questions quote the owner's Ideaverse, so they are owner data (hard rule 3): the file
and every report live in the dev data dir, `%LOCALAPPDATA%\PersonalVault-dev\eval\`,
never in the repo, a test, a doc or a commit. Tests use a made-up vault and a made-up
file. JSON, UTF-8:

```json
{"questions": [
  {"id": "q01", "kind": "fact", "question": "…", "expect": ["CORE/Nhân Vật/A.md"],
   "words": ["…"]},
  {"id": "q09", "kind": "page", "page": "CORE/Nhân Vật/A.md",
   "question": "Nhân vật này xuất hiện lần đầu ở chương nào?",
   "expect": ["CORE/Cốt Truyện/Chương 2.md"], "words": ["2"]},
  {"id": "q20", "kind": "tags", "scope": "fiction.fiction", "question": "Tìm 1 bộ truyện HE, 1v1, cổ trang",
   "expect": ["entry:Phượng Hoàng Lệnh"], "words": ["Phượng Hoàng Lệnh"]},
  {"id": "q12", "kind": "page", "page": "CORE/Nhân Vật/B.md",
   "question": "Nhân vật này xuất hiện lần đầu ở chương nào?", "expect": [],
   "words": ["chưa có chương"]},
  {"id": "q24", "kind": "not_found", "question": "…"}
]}
```

- `id`: unique, 1–20 characters. `question`: 1–500 characters (the ask form's rule,
  `answers.question_message`).
- `kind` (`QuestionKind(StrEnum)`): `fact` (a general question), `page` (asked about
  `page`, as "Hỏi về trang này"), `tags` (names tags, brief sample 1), `not_canon` (only
  `IDEAS/` or `SANDBOX/` holds the answer), `not_found` (the vault does not hold it).
- `page`: required for `page`, refused for the others. `scope`: optional, a
  `SearchScope` value, default `all`; refused with `page`.
- `expect`: the sources that hold the answer, at least one, except `not_found` (none
  allowed) and `page` (may be empty: the answer is a lookup fact that cites no source,
  such as "Cốt Truyện chưa có chương nào." while the vault has no chapter); with none,
  `found`, `first` and `cited` are not scored. A page is its `Page.path` (relative to the vault, `/` separators, as stored);
  an entry is `entry:` + its exact title.
- `words`: optional; every word must appear in the answer (compared after
  `normalize_name`, as a substring). Not allowed for `not_found`.
- Loading checks every question before anything runs and lists every problem at once
  (Texts); one problem → nothing runs. Pages and entries are resolved
  (`reader.selectors.all_pages`, `assistant.selectors.visible_chunks` with an
  indexed kind and that title): an unknown or hidden one, or an entry title shared by
  two entries, is a problem.

### The set (Claude drafts, owner checks)
About 25 questions in Vietnamese, every kind present:
- 8 `fact` on `CORE/` (characters, places, systems), 2 of them worded without the page's
  own words (meaning search), 1 using Hán Việt names;
- 3 `page` on first appearance in Cốt Truyện and 3 `page` "cho tôi thông tin của nhân vật
  này" (brief samples 2 and 3);
- 2 `not_canon`; 4 `not_found` (2 about Overlord itself, 2 about real-world facts);
- 4 `tags` or scoped questions on the made-up catalogue: about 12 made-up stories, films
  and places (with tags, Mô tả and Nhận xét), which Claude adds to the dev
  database with the app's own services; never real titles.
Claude drafts the questions by reading Ideaverse (read only; the text passes through
Claude's service as any file Claude reads); the owner checks the expected answers
(owner, 2026-12-17).

### The command (`manage.py assistant_eval`)
`uv run python backend/manage.py assistant_eval <file> [--sources-only]
[--system-prompt <file>] [--only q01,q05]`
1. Loads and checks the file (above).
2. Brings the index up to date: scans Ideaverse (`reader.services.scan_ideaverse`, the
   admin button's call; entries are already indexed on every write) without starting the
   background vector pass (`vectors.defer_vectors()`), then computes the missing vectors
   at once (`vectors.embed_now(embedder=…)`: waits for a running
   background pass, then embeds what is missing; a scan from admin during
   it still gets its full background pass afterwards), printing the count. An Ollama problem here stops the
   run with its text (slice 3 texts, "… rồi chạy lại.").
3. Runs each question through
   the same pieces as an answer job: `gather_sources`, `build_messages`, the writer
   (`OllamaWriter` of `ANSWER_MODEL`, 15-minute `Cancel`), `parse_answer`. One at a time;
   while it runs, an answer job asked from admin may wait for Ollama (the run is a
   developer tool; accepted). `--sources-only` stops after `gather_sources` (no answer
   model; used to compare embedding models). `--system-prompt` replaces the system
   prompt for this run (UTF-8 text file) to try a prompt change. `--only` runs the listed
   ids. No source → `no_sources` without calling the writer, as the answer job (facts
   alone are not enough).
4. An Ollama unavailable or model missing error stops the run (its text); any other
   failure is recorded on that question and the run goes on (a failed query embedding:
   "Ollama báo lỗi khi tính vector (mã {status}). Chạy lại sau.").
- The command refuses the real-use settings, and a report folder outside `DATA_DIR` or
  inside the repo (hard rule 3; settled in the build, 2026-12-17).
5. Writes two files to `<DATA_DIR>/eval/` named `<YYYYMMDD-HHMMSS>-<label>` where `label`
   is `sources-<embed model>` or `<answer model>-<embed model>` (`:` and `/` replaced by
   `-`): `.json` (every field below) and `.md` (the same for reading). Prints one line per
   question and the summary (Texts). Nothing is logged but ids, counts and times.

### What is measured (pure functions in `apps/assistant/evaluation.py`)
Per question:
- **Sources**: `found` = expected sources among the (at most 8) sources ÷ expected;
  `first` = the number of the first expected source, or none. `words_only` reason.
- **Answer** (not with `--sources-only`): state; the answer text after `parse_answer`;
  `cited` = it cites at least one expected source; `words` = share of `words` present;
  `refused` = the text, citations removed, equals "Không tìm thấy trong nguồn." (after
  `normalize_name`, final `.` optional); `canon` = contains "chưa canon"; `markdown` =
  a line starting with `#`, `-`, `*` or `1.`, or `**` anywhere.
- **Pass**: state `done` and no `markdown`, and: `not_found` → `refused`; others → not
  `refused`, `cited` (when `expect` is not empty), `words` = 1, and for `not_canon` also
  `canon`.
- **Times and size**: seconds to gather, to the first word, to the end; Ollama's
  `prompt_tokens` and `answer_tokens`; `cut` = `prompt_tokens` ≥ `num_ctx` (6144, the
  writer's `NUM_CTX`: the prompt was cut, sources were lost).

Summary: passes / questions (and per kind); mean `found` (shown as a whole percent);
MRR (mean of 1 ÷ `first`, 0 when none; two decimals); both over the questions with
`expect`, so `not_found` ones are left out; median, 90th percentile and longest total time; median `prompt_tokens`; how
many were `cut`, `timed_out` or `failed`.

### Candidates (Ollama library tags, checked 2026-12-17; all released > 2 weeks ago)
- Embedding: `bge-m3` (1.2 GB, current) and `qwen3-embedding:0.6b` (639 MB; brief's
  fallback). Qwen3-Embedding expects queries as `Instruct: {task}\nQuery:{query}` and
  documents plain (verified on Context7, the model's README, 2026-12-17), so a query
  sent to a model whose name starts with `qwen3-embedding` gets the prefix
  `Instruct: Given a question or search words, retrieve note passages that answer or match them\nQuery:`
  (`chunking.query_text(query, model=…)`, used by `selectors.query_vector` for search
  and answers); other models get the query as now.
- Answer, laptop (CPU, 15.6 GB RAM): `qwen3:4b` (2.5 GB, then current), `qwen3.5:4b`
  (3.3 GB), `gemma4:e2b` (about 4.6 GB).
- Answer, desktop (RTX 2070, 8 GB): `qwen3:8b` (5.2 GB, brief), `qwen3.5:9b` (6.6 GB).
  Quality is the same model on either machine, so their answers are measured on the
  laptop now (slow, run overnight); their speed on the desktop is measured when it is
  set up (Phase 5 slice 10), with the same command.
- About 20 GB of downloads on the laptop (105 GB free, checked 2026-12-17); unchosen
  models are removed after the runs (owner, 2026-12-17).

### How the choice is made (technical, Claude)
- **Embedding**: run `--sources-only` once per embedding model (each switch recomputes
  every vector: about 13 minutes on the laptop, slice 3). Higher mean `found` wins; within
  0.03, the higher MRR; still within 0.03, `bge-m3` (no change). The same model on both
  machines (one owner guide line, one behaviour).
- **Answer model, laptop**: full runs with the chosen embedding. The most passes wins;
  a model within 1 pass of the best and faster (median total) wins over it. A model is
  out if its median total time is over 5 minutes, or any question timed out (brief §8).
  So more right answers beat speed while under 5 minutes (owner, 2026-12-17).
- **Answer model, desktop**: the same rule with a 1-minute median, decided at the
  desktop's setup; until then the desktop uses the laptop's model.
- **Prompt**: when a failure repeats across models (markdown, missing citations, false
  "Không tìm thấy trong nguồn."), Claude tries a changed system prompt with
  `--system-prompt` on the failing questions, then the whole set; a change that adds
  passes without losing any goes into `8-7b`.
- `cut` on any question → `8-7b` lowers the source count or raises `num_ctx` (whichever
  the measured `prompt_tokens` show fits).

### Settings
- `dev` and `prod`: `EMBED_MODEL = env.get("PV_EMBED_MODEL", EMBED_MODEL)` and
  `ANSWER_MODEL = env.get("PV_ANSWER_MODEL", ANSWER_MODEL)` (base keeps the defaults;
  `test` unchanged). `.env.example` documents both, commented out.
- Changing `PV_EMBED_MODEL` recomputes every vector in the background after the next
  scan or "Tính vector" (slice 3 rule: a vector of another model is pending); search
  works by words meanwhile.

### Visibility
- NSFW records are never read, as everywhere here. Reports hold Ideaverse text and made-up entries, in the dev data
  dir only (`.gitignore` is not involved: the folder is outside the repo).
- After each question and again just before the reports are written (in one
  transaction), every result is re-checked with the answer job's readable rule
  (`retrieval.context_visible`): a source, fact page or tag hidden or changed since →
  that question becomes `failed` with "Nguồn thay đổi trong lúc đánh giá. Chạy lại." and
  keeps no source or text (settled in the build, 2026-12-17).
- The first output line is the scan message of the admin button (page and link counts
  of the whole Ideaverse source, counts only, never a name).
- No endpoint, admin page or canary probe is added: nothing new is reachable from a
  request. `chunking.query_text` changes only the text sent to Ollama.
- **Local models only** (settled in the build, 2026-12-17): every embed and chat request
  names the model with Ollama's `:local` suffix (`bge-m3` → `bge-m3:latest:local`), so
  Ollama runs it on this machine and answers 404 for a model it would route to its cloud
  (brief §8: no cloud LLM). Verified on the laptop's Ollama 0.40.20, 2026-12-17: a pulled
  model answers, a missing one gives 404 (shown as "model missing"). Needs Ollama 0.40.20
  or newer (`docs/tech-stack.md`).

### How the owner uses it
1. **Máy bàn, sau khi chọn.** The owner guide says: "Máy bàn: thêm dòng
   `PV_ANSWER_MODEL=qwen3.5:9b` vào file `.env`, chạy `ollama pull qwen3.5:9b`, rồi khởi động
   lại app." (model name per the result). Hỏi trợ lý then answers with it.
2. **Chạy lại khi có model mới (tuỳ chọn).** In PowerShell, in the repo folder:
   `$env:PV_ANSWER_MODEL='qwen3.5:4b'; uv run python backend/manage.py assistant_eval
   $env:LOCALAPPDATA\PersonalVault-dev\eval\questions.json` → "Quét Ideaverse: …",
   "Tính vector (bge-m3): 0 đoạn cần tính.", "[1/25] q01 Xong sau 1 phút 50 giây · đạt",
   …, "Đạt 21/25 câu · nguồn đúng 88% · trung vị 2 phút 5 giây · lâu nhất 4 phút 30
   giây. Báo cáo: C:\…\eval\20261218-091500-qwen3.5-4b-bge-m3.md".
3. **File câu hỏi sai.** "Câu q07: không thấy trang CORE/Nhân Vật/B.md." and "Không chạy
   câu nào. Sửa file câu hỏi rồi chạy lại."

### Texts (command output)
| Where | Text |
|:-|:-|
| File | "Không thấy file câu hỏi: {path}."; "Không đọc được file câu hỏi ở dạng UTF-8: {path}."; "File câu hỏi không phải JSON hợp lệ (dòng {line}, cột {column})."; "File câu hỏi cần một danh sách “questions”."; "Câu {id}: “expect” cần là danh sách chuỗi." (same for “words”) |
| Guards | "Chạy đánh giá với cấu hình phát triển của app."; "Thư mục báo cáo đánh giá cần nằm trong thư mục dữ liệu phát triển, ngoài repo."; "Không ghi được báo cáo đánh giá trong {folder}." |
| Question problems | "Câu {n}: thiếu “id”." ({n} = position from 1 when the id is missing); "Câu {id}: trùng id."; "Câu {id}: “kind” không hợp lệ: {value}."; "Câu {id}: thiếu “question”."; "Câu {id}: {question_message text}"; "Câu {id}: loại “page” cần “page”."; "Câu {id}: chỉ loại “page” mới có “page”."; "Câu {id}: “scope” không hợp lệ: {value}."; "Câu {id}: không dùng “scope” cùng “page”."; "Câu {id}: cần ít nhất một nguồn trong “expect”." (kinds other than `page` and `not_found`); "Câu {id}: loại “not_found” không có “expect” hay “words”."; "Câu {id}: không thấy trang {path}."; "Câu {id}: không thấy mục {title}."; "Câu {id}: có nhiều mục tên {title}."; "Câu {id} trong --only không có trong file." |
| Stop | "Không chạy câu nào. Sửa file câu hỏi rồi chạy lại."; "Không thấy file prompt: {path}."; a scan problem: its Reader message; not configured "Chưa đặt Ollama cho app này."; unavailable "Không kết nối được Ollama ở {url}. Mở Ollama rồi chạy lại."; busy (a timeout) "Ollama trả lời chậm quá (đang bận hoặc đang nạp model). Chạy lại sau ít phút."; model missing (embedding or answer) "Ollama chưa có model {model}. Mở PowerShell, chạy: ollama pull {model}, rồi chạy lại."; another Ollama error while computing vectors "Ollama báo lỗi khi tính vector (mã {status}). Chạy lại sau." |
| Progress | the scan result message as the admin button shows it ("Ideaverse: …"); "Tính vector ({model}): {n} đoạn cần tính."; then "Đã tính {n} đoạn." |
| Per question | "[{i}/{total}] {id} {short state} sau {elapsed} · {đạt \| chưa đạt}" (`--sources-only`: "[{i}/{total}] {id} nguồn đúng {found}%") |
| Summary | "Đạt {passes}/{n} câu · nguồn đúng {found}% · trung vị {median} · lâu nhất {max}. Báo cáo: {path}"; `--sources-only`: "Nguồn đúng {found}% · MRR {mrr} · Báo cáo: {path}" |

Short states and elapsed as slice 6.

### Design
- `evaluation.py` (layer `(indexing) : (vectors) : (answers) : (evaluation)`): `Question`,
  `QuestionKind`, `load_questions(text) -> list[Question]` (raises `QuestionFileError`
  with every problem), `run_question(question, *, embedder, writer, system) ->
  QuestionResult`, scoring functions, `summary(results)`, `report_markdown(...)`,
  `report_json(...)`.
- `management/commands/assistant_eval.py` (top layer, with `admin` and `api`): arguments,
  scan, `embed_now`, the loop, files, output.
- `vectors.embed_now(*, embedder) -> int`. `prompts.build_messages(…, system=SYSTEM_PROMPT)`
  (keyword-only). `chunking.query_text`.
- Settings in `dev.py` and `prod.py`; `.env.example`.
- No new dependency (`json`, `statistics`, `argparse` via Django commands).

### Deferred
A reranker (brief §8: none, no torch); tuning BM25 weights or the fusion constant;
an LLM judging answers (the checks above are plain rules; Claude reads the reports);
the desktop's speed run (Phase 5 slice 10).

Decisions (owner, 2026-12-17): about 20 GB of candidate models pulled on the laptop and
the unchosen removed; Claude drafts the questions from Ideaverse, the owner checks them;
the answer model with more passes wins while its median stays under 5 minutes, the
faster one only within 1 pass.
Expected answers (owner, 2026-12-17): each question carries an `answer` field (the full
reference answer, read by Claude, not scored; the loader ignores it) and `words` hold the
key facts of that answer, so a brief answer that leaves a fact out does not pass. A
smaller laptop model answering less fully is accepted.

### Results (laptop, 2026-12-17/18)
Run by Claude with the command above on the laptop (CPU), 25 questions, PUBLIC mode.
Reports stay in the dev data dir (`eval\`); under the Claude desktop app `%LOCALAPPDATA%`
is that app's own package folder (`…\Packages\Claude_…\LocalCache\Local`), so the files
are there, not in the folder Explorer shows.

**Embedding** (`--sources-only`): `bge-m3` found 92 %, MRR 0.85; `qwen3-embedding:0.6b`
found 92 %, MRR 0.84 → within 0.03 → **`bge-m3` stays** (no change, half the embedding
time: about 6 against 12 minutes for the whole vault).

**Answer model** (with `bge-m3`, current prompt):

| Model | Passes | Median | Longest | Note |
|:-|:-|:-|:-|:-|
| `qwen3:4b` | 11 (not real) | 3 min 29 s | 7 min 18 s | The tag is now a thinking-only model (`ollama show`: thinking levels `true` only): it ignores `think: false`, writes English reasoning into the text and stopped at `num_predict` 1024 inside it on 17 of 25 questions; the words matched in the reasoning. Scored on the text after `</think>`: about 5. Out. |
| `qwen3.5:4b` | 10 | 55 s | 5 min 3 s | Clean, correct, brief answers. **Chosen for the laptop.** |
| `gemma4:e2b` | 4 | 11 s | 55 s | Leaves facts out, refuses wrongly. Out. |
| `qwen3:8b` | 8 | 1 min 35 s | 3 min 7 s | Laptop CPU; two answers in markdown. |
| `qwen3.5:9b` | 12 | 2 min 8 s | 15 min (1 timed out) | Laptop CPU. Best quality: **desktop candidate**. |

Desktop: quality favours `qwen3.5:9b` (12 against 8). Speed measured on the desktop
(RTX 2070, 2026-12-21) with 8 short questions written for timing, since the 25-question
file is on the laptop: median about 5 s, 9 s at most once loaded; the first answer after a cold load
took 2 min 13 s (once, while the test suite had just ended). Well under the 1-minute
median → **`qwen3.5:9b` for the desktop**, set by `PV_ANSWER_MODEL` in its `.env`; without
it the desktop uses `qwen3.5:4b` (median 3 s). After the smaller context and the question
embedding on the CPU (same day, same questions): the 9B model runs wholly on the card beside
`bge-m3` on the CPU, longest answer including the load 19 s (4B: 14 s), median 5 s (4B: 3 s),
no prompt cut, 7 of 8 passed with either model (6 and 5 before; so small a set varies by
chance).
The first vector pass (913 chunks) took under 3 minutes.

**Prompt**: v2 (asks for every related detail) passed 12 but lost p04 and made the 4B
model invent facts (a wrong spouse link, ranks mixed between branches) → rejected. v3
(only: facts may answer without a number, open with "Đây là ý tưởng, chưa canon.", refuse
with one sentence) passed the same 10 → no gain, not adopted. The prompt stays.

Failures shared by every model, and their cause:
- p01–p04 ("Hỏi về trang này"): the page's name never reaches the model (`build_messages`
  gets the question only), so "nhân vật này" is unknown; the no-chapter fact did not name
  the page either. Fixed in slice 7b.
- "chưa canon" missing from the answer text (c01): accepted; the source list already shows
  "chưa canon" for each such source (slice 6).
- c02: the only page that holds the answer has no headings, so the line sits in a long
  chunk of name lists and never ranks in the top 8 with either embedding model. Known
  limit (a page structure matter, not code).
- Brief answers missing key words: accepted for the laptop (owner, 2026-12-17).

Models removed from the laptop after the run: `gemma4:e2b`, `qwen3:8b`, `qwen3.5:9b`,
`qwen3-embedding:0.6b`; `qwen3:4b` after slice 7b changed the default (2026-12-18).

## Slice 7b — fixes from the evaluation

### What the owner gets
- "Hỏi trợ lý" answers in clean Vietnamese with `qwen3.5:4b` instead of English reasoning
  cut off mid-way.
- "Hỏi về trang này" knows which page it is asked about ("nhân vật này" works).
- After updating: run `ollama pull qwen3.5:4b` once on each machine (the app's
  model-missing message says the same).

### Rules
1. **Default answer model** `qwen3.5:4b` (`config/settings/base.py`; `.env.example`
   comment "Default: qwen3.5:4b"). `PV_ANSWER_MODEL` still overrides it per machine.
2. **Page name in the prompt**: `build_messages(question, sources, facts, *,
   page_title: str | None = None, system=SYSTEM_PROMPT)`; with a title, the block
   `Trang đang hỏi: {page_title}` comes right before `Câu hỏi: …`. The answer job passes
   its `page_title`; the evaluation passes the title of a `page` question's page
   (resolved while loading), as the job already holds it; nothing new is read.
3. **No-chapter fact** names the page (Texts → Facts, slice 6 table).
4. **Leaked reasoning**: `parse_answer` first removes `<think>…</think>` blocks as now,
   then, if a `</think>` is still left, keeps only the text after the last one (a
   thinking-only model writes its reasoning with the closing tag only). Known limit: while
   such a model streams, its reasoning shows until the answer ends; the default model does
   not think, and the evaluation now scores only the answer.
5. **Evaluation order**: read the question file → read the prompt file → scan Ideaverse →
   load and select questions → `embed_now` → the loop. A fresh dev database has no pages
   until the scan, so loading first reported every page as missing.

### Steps
1. Codex builds plan `8-7b` (tests first). 2. Claude reviews, re-runs `--only
p01,p02,p03,p04,p05,p06` with `qwen3.5:4b`, records the result above, updates the owner
guide, and removes `qwen3:4b` from the laptop.

### Result (laptop, 2026-12-18)
Page questions p01–p06 with `qwen3.5:4b`: 1 of 6 pass, as before the fix; sources found
100 %, median 53 s. The page name and the no-chapter fact now reach the model (checked
in the user message): "nhân vật này" answers name the right page and no longer mix two
characters up, but stay brief (the accepted laptop limit). p01–p02 ("xuất hiện lần đầu ở
chương nào?") still answer "Không tìm thấy trong nguồn." although the fact says Cốt
Truyện has no chapter: the 4B model prefers the refusal. A prompt line saying the facts
are certain and may answer on their own passed 0 of 6 (p04 lost) → not adopted. Known
limit: first-appearance questions belong to "Tra cứu trang này" (slice 5, exact); the
owner guide says so.

## Limits of a question — only canon, words a source must or must not have

### What the owner gets
On **Hỏi trợ lý**, under the question, three limits, all empty at first: a box **Chỉ canon**, a line
**Phải có từ** and a line **Không được có từ**. What a limit leaves out never reaches the model, and the answer
page says which limits were used. After an answer, **Sửa câu hỏi này** opens the form with that question and its
limits filled in, so changing one of them needs no typing again.

### Approach
Khoj (AGPL, looked at 2026-12-26, no code taken) writes the limits inside the question (`+"word"`, `-"word"`), wants
every `+` word and no `-` word, and narrows the notes before it ranks them by meaning. Taken over: that logic, and
the order (limit first, rank after). Not taken over: the signs inside the question (one more thing to remember),
matching inside a word (`linh` would hit `flinh`), one word at a time (Vietnamese words are mostly two syllables),
and judging each section alone (rule 3).

### Rules
1. **Only canon**: only sources whose `canon_of` is `canon`, applied to the candidates before ranking and to the
   pages a fact names. Stories, films and places are canon, so they stay. The chapters of the lookup lie in `CORE/`.
   What the lookup finds does not change ("Tra cứu trang này" says the same); only its related pages are narrowed.
2. **Words**: typed with commas between them; what stands between two commas is one word or phrase, compared as
   whole words in that order (`linh văn` is found in "Linh văn cổ" and "linh-văn", not in "linh hồn" or "văn linh").
   Upper case and punctuation do not matter. **Accents do** (`linh van` does not find `linh văn`), as everywhere in the app
   (brief §8: search without accents is not needed). A phrase with Chinese, Japanese or Korean characters is found
   anywhere in the text, as in vault search (`has_cjk`). Known limit: `hoà` and `hòa` are two spellings, as in search.
3. **Judged as a whole**: a page, story, film or place is kept or left out as one thing, by all the text the assistant
   can read of it: title, headings and text (for an entry also its labels, tags and Nhận xét, so `Phim` leaves out every film). A phrase cut in two between two chunks still counts.
   It must have **every** word of "Phải có từ" and **none** of "Không được có từ".
   Judged by section, a story with the tag Ngược would come back through its Nhận xét, which does not repeat the tag.
4. The limits come on top of "Hỏi về" and of the tags in the question. They are applied to the candidates before and
   again after the question is embedded, with everything else.
5. **"Hỏi về trang này"** offers only "Chỉ canon": the page is already chosen, so "Hỏi về" and the word lines are not
   shown. Of the pages one link away only canon ones are read or named. A page that is itself not canon is refused with a
   text that says what to do; nothing is asked. If the page stops being canon between the question and the search, the job ends `no_sources`.
6. **Nothing left** → `no_sources`, Ollama is not called; the text says that limits were set and how to change them.
   The same text whether nothing passed the limits or nothing that passed fits the question. Nothing left to read → `words_only`
   is null and no note shows: "chưa có vector" would name the wrong cause. Something left but nothing found → the note stays (Ollama may be
   off), and the job keeps one of the pieces left as its evidence: once that one is hidden or changed, the answer is gone like any other,
   so the note never says that a now hidden entry had the word. A word that only an NSFW
   entry has answers exactly like a word nobody has.
7. **Checks**: empty parts between commas are ignored, the same word twice counts once; a part without a letter or digit
   and a line over 200 characters are refused, with everything typed kept.
8. **Sửa câu hỏi này** opens `ask/?from=<job id>` with the question, "Hỏi về", the page and the limits of that job; an answer
   that can no longer be shown → the empty form. "Hỏi câu khác" stays as it is: an empty form.
9. The limits live with the job in memory like the question, are never logged, and travel in a POST body only. The model is not told of them.

### API
`AnswerAskIn` gets `only_canon: bool = false`, `must_have: [str] = []`, `must_not_have: [str] = []` (one item, one word or
phrase; a comma inside an item separates words, as on the form; the 200 characters count the cleaned words joined by `,`). `AnswerOut` gets the same three, as typed. 422 `{detail}` for the
checks of rule 7, for a page that is not canon with `only_canon`, and for words together with `page_id` (never ignored silently).

### How the owner uses it
1. **Only canon.** `Hắc Long là con của ai?`, Chỉ canon → `IDEAS/Hắc Long` is not read; the answer comes from `CORE/`, and
   the page says "Giới hạn: chỉ canon."
2. **Must have.** Hỏi về: Truyện, `Truyện nào có nữ chính mạnh?`, Phải có từ `trọng sinh, HE` → only stories with both.
3. **Must not have.** `Tìm một bộ truyện để đọc cuối tuần`, Không được có từ `ngược` → a story with the tag Ngược is
   left out whole, though its Nhận xét does not say so.
4. **A typo.** Phải có từ `linh vawn` → the nothing-left text. Sửa câu hỏi này → everything is still there; `linh văn` → an answer.
5. **About a page.** `Lam Phong` → Hỏi về trang này, Chỉ canon → a linked page in `IDEAS/` is neither read nor named.
   The same on `IDEAS/Hắc Long` → "Trang này chưa canon. …"; without the box it is asked as before.

### Texts
| Where | Text |
|:-|:-|
| Box | "Chỉ canon"; help "Bỏ qua trang trong IDEAS và SANDBOX. Truyện, phim, địa điểm vẫn được đọc." (on a page: "Bỏ qua trang liên quan nằm trong IDEAS và SANDBOX.") |
| Lines | "Phải có từ", placeholder "Ví dụ: linh văn, Bạch Lão", help "Chỉ đọc trang, truyện, phim, địa điểm có đủ các từ này. Ngăn cách bằng dấu phẩy, gõ đúng dấu."; "Không được có từ", placeholder "Ví dụ: ngược", help "Bỏ qua cả trang, truyện, phim, địa điểm có một trong các từ này." |
| On the answer | "Giới hạn: chỉ canon; phải có “linh văn”, “Bạch Lão”; không có “ngược”." (only the parts that were set) |
| Nothing left | "Không tìm thấy nguồn nào cho câu hỏi này trong giới hạn đã đặt. Xem lại chính tả và dấu của các từ, hoặc bấm “Sửa câu hỏi này” để bớt giới hạn." (the middle part only with words: "… đã đặt. Bấm “Sửa câu hỏi này” để bớt giới hạn.") |
| Refused | "{label}: gõ từ có chữ hoặc số, ngăn cách bằng dấu phẩy."; "{label}: gõ ngắn hơn (tối đa 200 ký tự)."; "Trang này chưa canon. Bỏ chọn “Chỉ canon” rồi hỏi lại."; API only: "Khi hỏi về một trang thì không dùng được “Phải có từ” và “Không được có từ”. Bỏ các từ đó hoặc hỏi chung." |
| Link | "Sửa câu hỏi này" |

### Design
- `retrieval.py`: `SourceLimits(only_canon, must_have, must_not_have)` (frozen; its `text` is the "Giới hạn" line, empty without
  limits), `NO_LIMITS`, and `gather_sources(…, limits=NO_LIMITS)`. The evaluation passes none.
- `answers.py`: `start_answer(…, limits=NO_LIMITS)` checks and cleans them; `AnswerJob.limits`.
- `admin.py`, `ask.html`, `answer.html`, `answer_part.html`, `api.py`, `schemas.py`. No new module, model or dependency.

Decisions (owner, 2026-12-26): a page or entry is judged as a whole; every "phải có" word, no "không được có" word; about a page
only "Chỉ canon", refused on a page that is not canon; "Sửa câu hỏi này".
