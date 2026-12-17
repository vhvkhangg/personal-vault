# Plan 8.6 — answers with progress and citations (`assistant`)

Spec: [modules/assistant.md](../modules/assistant.md) → Slice 6 (slices 3–5 rules stay).
Every rule, label, message and the system prompt are there; copy the texts exactly.
Templates to follow: `vectors.py` (daemon thread, status lock, own connection),
`adapters.OllamaEmbedder` (loopback rule, errors), `admin.search_view` and
`templates/assistant/lookup.html` (Reader layout), `reader/static/reader/preview.js`
(fetch with `X-PV-Passive`), `tests/ollama.py`, `backend/tests/canary/`.

## Goal
"Hỏi trợ lý" in admin and `/api/assistant/answers` answer a question from at most 8
visible chunks through the local Ollama chat model, as a background job with its step,
time and growing text, citations `[n]` that open each source, Dừng, and a 15-minute
stop. A question about a page also reads its slice 5 lookup.

## Approved ask-first items
None needed: no migration, no dependency (standard library only), no sync or
privacy-rule change; new endpoints and in-memory jobs only. Owner decisions
(2026-12-16) are in the spec's Decisions line.

## Settled with this plan
- **settings/base.py**: `ANSWER_MODEL = "qwen3:4b"`.
- **adapters.py**: `ChatMessage(role, content)` frozen; `WriteStats(prompt_tokens: int,
  answer_tokens: int)`; `Cancel` (holds the writer's socket; `cancel()` sets a flag and
  shuts the socket down with `SHUT_RDWR`, safe to call before the socket exists or
  twice); `AnswerWriter` Protocol `write(messages, *, on_text, cancel) -> WriteStats`;
  `OllamaWriter(url, model)` on `http.client.HTTPConnection` (same loopback check as
  the embedder; no proxy, no redirect), body and option values from spec → The writer;
  `UnconfiguredWriter`; `default_writer()`; errors `AnswerModelMissing(OllamaError)`,
  `AnswerCancelled(OllamaError)`. Connection timeout: the time left to the job deadline.
- **prompts.py** (pure; import-linter: `"(chunking) : (entry_sources) : (prompts)"`):
  `Canon(StrEnum)` `CANON = "canon"`, `NOT_CANON = "not_canon"`; `canon_of(source_key,
  folder) -> Canon | None`; `SYSTEM_PROMPT`; `build_messages(question, sources, facts)`;
  `AnswerText(parts: tuple[str | int, ...], cited: frozenset[int])` and
  `parse_answer(text, count) -> AnswerText` (int parts are citation numbers; text with
  marks rebuilt as `[n]` for the API).
- **selectors.py**: `rank_chunks(query, *, mode, candidates, vector)` (today's
  `_rank_chunks` with `candidates` in place of `_scoped(…)`; search calls it with
  `_scoped(visible_chunks(mode=…), scope)`); `query_vector(query, *, mode, embedder,
  candidates, timeout)` (today's `_query_vector`; search passes 10, answers 120).
- **retrieval.py** (new; import-linter: `"(retrieval)"` between
  `"(indexing) : (vectors) : (answers)"` and `"(lookups)"`): `Source(number, kind, id,
  title, location, heading, path, body, canon)` with `anchor`; `Gathered(sources,
  facts: tuple[str, ...], tags: tuple[str, ...], words_only)`;
  `gather_sources(question, *, mode, scope, page_id, embedder) -> Gathered` (spec →
  Sources; embed outside, rank inside one `transaction.atomic()`). Fact texts here.
- **answers.py** (new): `AnswerState(StrEnum)` (spec values); `AnswerBusy`;
  `AnswerNotFound`; `AnswerJob` (spec fields; `elapsed_seconds`, `state_text`,
  `short_state`); module store `_jobs: dict[UUID, AnswerJob]` under a `Lock`, newest
  20 kept; `start_answer(question, *, mode, scope, page_id) -> AnswerJob` (checks the
  page with `reader.selectors.get_page`, raises `PageNotFound`; raises `AnswerBusy`;
  then `_spawn(job)`); `_spawn` starts the `pv-answer` thread running `run_answer(job,
  embedder=default_embedder(), writer=default_writer())` and a `threading.Timer` at
  `created + 15 min` that cancels with `timed_out`; `run_answer` (sync); `get_answer(id,
  *, mode)`, `stop_answer(id, *, mode)`, `recent_answers(*, mode)` (readable rule: spec →
  Visibility; unreadable → `AnswerNotFound`). Logs per spec (ids and numbers only).
- **schemas.py / api.py**: `AnswerAskIn(question 1–500, scope = ALL, page_id: UUID |
  None = None)`, `AnswerSourceOut`, `AnswerOut`, `AnswerListOut(id, question, state,
  created)`; the four endpoints (POST 202, 409 `{detail}` busy, 404 `{detail}` gone or
  hidden page; question without a letter or digit → 422 `{detail: "Gõ câu hỏi."}`).
- **admin.py**: `ask/` (GET/POST, `assistant_chunk_ask`), `answer/<uuid>/`
  (`assistant_chunk_answer`), `answer/<uuid>/part/` (`assistant_chunk_answer_part`),
  `answer/<uuid>/stop/` (POST, `assistant_chunk_answer_stop`); all `_private_mode`.
  A source's URL reuses `_hit_url`'s rule. Templates `ask.html`, `answer.html`,
  `answer_part.html` (auto-escaped, no `|safe`; the part carries
  `data-running="true|false"`); `static/assistant/answer.js`. Links in
  `reader/read.html` and `lookup.html` (under "Tra cứu trang này") and `search.html`.
- **Tests' Ollama stub**: `/api/chat` streams the request's user message back in 3
  NDJSON lines, then `{"done": true, "prompt_eval_count": 1, "eval_count": 1}`; models
  `missing` (404), `server` (500), `midstream` (`{"error": …}` line), `silent` (sleeps
  until the client closes, for Dừng and the deadline), `cite` (writes a fixed text with
  `[1]`, `[1, 99]`, `<think>x</think>`).
- **Test helper**: a fixture empties `answers._jobs` and replaces `answers._spawn` with
  a call to `run_answer` at once (the canary too); one threaded test uses the real one.
- Architecture test: add `canon_of`, `build_messages`, `parse_answer` only if the
  selector-mode rule flags them (they read no rows).

## Tests first (one line per rule)
- `canon_of`: `CORE/x` canon, `ideas`/`SANDBOX/a` not canon, `REFERENCE`, `DOCS`,
  `TEMPLATES`, root → `None`; NFC + casefold; another source → canon.
- `parse_answer`: `[1]`, `[1, 2]`, `[1,2]`; out-of-range dropped, empty mark removed;
  `<think>` removed; no markdown or HTML interpreted; `cited` correct.
- `build_messages`: exact layout (path absent when empty, "chưa canon", facts block
  only when facts), system prompt equals the spec text.
- `gather_sources` without page: only RAG-scope pages and indexed entries; scope narrows;
  empty-body chunks skipped; at most 8, fused order; tag found as whole words (`he` in
  `hè` no, one-character tag no), AND over entries, pages kept, `tags` in question
  order; PRIVATE tag ignored in PUBLIC mode.
- `gather_sources` with page: first-appearance section (≤ 2) first, page chunks (≤ 5),
  then related pages in RAG scope; page outside scope still read as not canon; facts
  texts for found / not found / no chapters / related; scope and tags ignored.
- privacy (every combination, small space): mode × chunk sensitivity × entry NSFW for
  sources; a PRIVATE-mode job 404 in PUBLIC; a PUBLIC job 404 after a source page's
  source or an entry becomes PRIVATE, and after a trash; recent list filtered.
- job: states in order; `no_sources` skips the writer; empty text → `failed` "no text";
  each Ollama error → its text with sources kept; app error text; busy while running
  (any mode); 21st job drops the oldest finished; stop of a finished job unchanged.
- writer: request body exact (`think` false, options); streamed text joined;
  404/500/mid-stream error/bad JSON/non-loopback URL; stop and deadline end a `silent`
  call within 2 s (`stopped`, `timed_out`), text so far kept.
- api: ask → 202 shape; GET, list, stop; 409, 404, 422 cases; OpenAPI names unique.
- admin: walk-throughs 1–8 rendered (texts exact: states, elapsed format, tags line,
  sources with "(không trích)" and "chưa canon", citation links to `#h-{n}` or the
  entry admin page); form errors keep the question; `?page=` hidden → plain form;
  page gone at POST → its text; part view alone; stop POST only; PUBLIC → PIN; gone →
  404 text; Reader, lookup and search pages show their new links; the part view with
  `X-PV-Passive: 1` does not refresh the PRIVATE timer. Walk-through 9 is the privacy
  line above.
- canary: probe `POST /api/assistant/answers` with `{"question": CANARY}` and with
  `{"question": "…", "page_id": <PUBLIC page>}` (`returns_data=True`), and the 404 checks
  of spec → Canary; positive control in PRIVATE mode.

## Risks
- Shutting a socket from another thread: test on Windows (the gate runs there). If
  `SHUT_RDWR` does not wake the read, stop and report; do not switch to polling.
- `num_ctx` 12 288 is an estimate for 8 Vietnamese sources; slice 7 measures from the
  logged `prompt_eval_count`.

## What the owner can use
Reader → Hỏi trợ lý / Hỏi về trang này (the model `qwen3:4b` is already on the laptop).
Claude updates `docs/owner-guide.md` at close.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; spec and
code names match; one commit `feat(assistant): answers with progress and citations`
(no push).

## Review
Round 1 (2026-12-17). Gate run by Claude; code-reviewer and privacy-reviewer found no
blocker and no leak. The spec now records what the build settled (PUBLIC answers hidden
when a source chunk changes, the page's chunks filled in `order`); no code change for
those.

1. **Important — the ask form loops on a stale `?page=`.** `admin.py` `ask_view` and
   `templates/assistant/ask.html` (the `<form method="post">` has no `action`).
   `GET ask/?page=<hidden or unknown id>` shows the plain form (correct), but the form
   posts back to `ask/?page=<id>`, so every "Hỏi" answers "Không có trang này nữa. Hỏi
   chung hoặc chọn trang khác." and the owner can never ask; the same after a POST whose
   page vanished. `test_admin_validation_retains_question_and_handles_missing_page`
   asserts that loop. Fix: the form's `action` is `{% url 'admin:assistant_chunk_ask' %}`
   plus `?page={{ page.pk }}` only when `page` is set (spec → Admin pages, updated).
   Test: GET `ask/?page=<unknown>`, POST to the rendered `action` with a question →
   redirect to an answer page with `page_id` `None`; after a POST whose page vanished,
   the re-rendered form's `action` is plain `ask/`.
2. **Nit — same-named tags in two groups.** `retrieval.py` `_matching_tags`: tags are
   unique per group only, so two visible "HE" tags give the line "HE, HE" and an AND
   that needs both. Fix (spec → Sources, step 2, updated): group matched tags by
   normalized name; each name is one requirement met by any of its tags (intersect the
   per-name entry sets from `list_entries(mode=…, tag_ids=[one id])`); `tags` lists each
   name once (first written form in group order); `tag_ids` keeps all of them for the
   readable check. Test: two groups with "HE", an entry with either one is a candidate,
   line "HE" once.
3. **Nit — gone text.** `answers.GONE` → the new text in spec → Texts → Gone ("…, và ẩn
   đi khi một nguồn của nó thay đổi."); update the tests that compare it.
4. **Nit — NFC.** `answers.start_answer`: `unicodedata.normalize("NFC", question)` before
   the checks, the prompt and the store (`backend.md`: user text NFC).
5. **Nit — one 422 shape.** `schemas.AnswerAskIn.question`: drop `min_length` /
   `max_length` so `question_message` alone answers 422 `{detail: str}` for empty, no
   letter and over 500 (OpenAPI says `ErrorOut`); test each case's body.
6. **Nit — test path.** `tests/test_prompts.py` reads `docs/modules/assistant.md` by a
   relative path; build it from `Path(__file__).resolve().parents[4]`.

Listed once, no change needed: `_selection` runs twice for a page question (accepted:
the first pass only feeds the vector check); `"ideaverse"` literal in `prompts.py`,
`Cancel`'s default timeout and `'not_canon'` in the template repeat constants;
`AnswerJob` and `Source` default `repr` hold question and body (nothing formats them).
