# Plan 8.7 — evaluation command and per-machine models (`assistant`)

Spec: [modules/assistant.md](../modules/assistant.md) → Slice 7 (slices 3–6 rules stay).
Every rule, label and message is there; copy the texts exactly. Templates to follow:
`answers.run_answer` (the pieces of one answer), `vectors._worker` (`_RUN` lock),
`reader/admin.scan_view` (scan call), `sync/management/commands/sync_now.py` (command
style, output), `tests/ollama.py`, `tests/test_retrieval.scan`, `tests/entries.py`.

## Goal
`manage.py assistant_eval <file>` checks a question file, brings the index and vectors up
to date, runs every question in PUBLIC mode through the answer pieces (or only the
source search with `--sources-only`), scores it by the spec's rules and writes a `.json`
and a `.md` report to `<DATA_DIR>/eval/`. `PV_EMBED_MODEL` / `PV_ANSWER_MODEL` choose the
models per machine. Qwen3-Embedding queries get their instruction prefix.

## Approved ask-first items
None needed: no migration, no dependency, no endpoint, no sync or privacy-rule change.
Owner decisions (2026-12-17) are in the spec's Decisions line. The real question file is
Claude's (outside the repo); tests use made-up data only.

## Settled with this plan
- **settings**: `dev.py` and `prod.py` add `EMBED_MODEL = env.get("PV_EMBED_MODEL",
  EMBED_MODEL)` and `ANSWER_MODEL = env.get("PV_ANSWER_MODEL", ANSWER_MODEL)` (import the
  base names explicitly for mypy); `.env.example` gets both, commented out, after
  `IDEAVERSE_PATH`: `# Ollama model for search by meaning on this machine. Default: bge-m3`
  / `# PV_EMBED_MODEL=` and `# Ollama model that writes answers on this machine.
  Default: qwen3:4b` / `# PV_ANSWER_MODEL=`.
- **adapters.py**: `NUM_CTX = 12288`, used in `OllamaWriter`'s options (no other change).
- **chunking.py**: `QWEN_QUERY_PREFIX` (spec text, exact) and `query_text(query, *,
  model) -> str`: the prefix + query when `model` starts with `qwen3-embedding`, else the
  query. **selectors.query_vector** embeds `query_text(query, model=settings.EMBED_MODEL)`.
- **prompts.build_messages(question, sources, facts, *, system=SYSTEM_PROMPT)**.
- **vectors.embed_now(*, embedder) -> int**: acquires `_RUN` (blocking: waits for a
  background pass), runs `embed_pending`, releases in `finally`; errors propagate.
- **evaluation.py** (new; import-linter layer `"(indexing) : (vectors) : (answers) :
  (evaluation)"`): `QuestionKind(StrEnum)` (`fact`, `page`, `tags`, `not_canon`,
  `not_found`); frozen `Question(id, kind, question, scope, page_id, expect:
  frozenset[UUID], words)`; `QuestionFileError(problems: list[str])`;
  `load_questions(text: str) -> list[Question]` (JSON parse, every spec check, problems
  in file order, resolution in PUBLIC mode: pages by `visible_pages(mode=PUBLIC)` and
  `path`, entries by `visible_chunks(mode=PUBLIC)` of `indexed_kinds()` with that
  `title`, distinct `page_id`); `select(questions, only) -> list[Question]` (unknown id
  → problem); frozen `QuestionResult` (spec → What is measured: `found`, `first`,
  `words_only`, `state`, `text` (after `parse_answer`, marks as `[n]`), `cited`, `words`,
  `refused`, `canon`, `markdown`, `passed`, `gather_seconds`, `first_word_seconds`,
  `total_seconds`, `prompt_tokens`, `answer_tokens`, `cut`, `problem`, plus the sources
  as `(number, title, location, expected)`); `run_question(question, *, embedder,
  writer: AnswerWriter | None, system) -> QuestionResult` (`None` = sources only; own
  `Cancel()`; time via `time.monotonic`; `OllamaUnavailable`, `EmbedModelMissing`,
  `AnswerModelMissing`, `OllamaNotConfigured` propagate; other errors → `failed` with
  `answers._problem_text`); pure scoring helpers; `summary(results) -> Summary`;
  `report_json(meta, results, summary) -> str`; `report_markdown(...) -> str`; the
  output line texts. `meta`: started time, file name, models, `--sources-only`, prompt
  file name. Reuse `AnswerState` and its short states; elapsed as `state_text`.
- **management/commands/assistant_eval.py** (new; top layer becomes `"(admin) | (api) |
  (templatetags) | (management)"`): arguments `file`, `--sources-only`,
  `--system-prompt`, `--only` (comma list); order: read file → load/select (print every
  problem, then the stop text, exit code 1) → prompt file → scan Ideaverse (`ReaderError`
  → its message, exit 1) → `embed_now(embedder=default_embedder())` with its two lines →
  the loop with one line per question → write both files (`mkdir(parents=True,
  exist_ok=True)`, UTF-8, name rule of the spec) → summary line. Ollama stops: the
  spec's texts, exit 1, no report. Output via `self.stdout` / `self.stderr`; no `print`.

## Tests first (one line per rule)
- settings: `PV_ANSWER_MODEL` / `PV_EMBED_MODEL` in the environment override the dev
  defaults; unset → base defaults (test the `env.get` lines through a small reload or a
  direct call, whichever the existing settings tests use).
- `query_text`: `qwen3-embedding:0.6b` → exact prefix + query; `bge-m3` → unchanged;
  search with the stub embedder receives the prefixed text when the setting says so.
- `build_messages(system=…)` replaces only the system message; default unchanged.
- `embed_now`: computes pending vectors; waits while `_RUN` is held, then runs.
- `load_questions`: one test per problem text of spec → Texts (every row), several
  problems listed together in file order, nothing returned when any; valid file → the
  resolved ids; a PRIVATE page or NSFW entry in `expect` → "không thấy" (PUBLIC
  resolution); two entries with one title → "có nhiều mục".
- scoring: `found` and `first`; `cited`; `words` after `normalize_name`; `refused` with
  and without the final `.` and with citations around it; `canon`; each `markdown`
  marker; `passed` per kind (one passing and one failing case each); a `page` question
  with empty `expect` passes without a citation and is left out of `found`/MRR; `cut` at
  12 288.
- `summary`: passes per kind, mean `found` and MRR over questions with `expect` only,
  median / 90th percentile / longest, counts of `cut`, `timed_out`, `failed`.
- `run_question` (made-up vault, `ollama_stub`): sources-only skips the writer; a full
  run returns text, tokens, times; mid-stream error → `failed` with its text and the run
  goes on; unavailable and model missing propagate.
- privacy: a question whose best source is a PRIVATE chunk never gets it in PUBLIC mode
  and the report text holds no canary (PRIVATE made-up entry with the canary title).
- command: walk-throughs 2 and 3 (output lines exact, files written with the name rule,
  JSON fields, `.md` lists each question with its sources and answer); `--only`;
  `--sources-only` lines; `--system-prompt` reaches the writer; missing prompt file;
  Ollama unavailable → its text, exit 1, no report; bad JSON → line and column.

## Risks
- `embed_now` holding `_RUN` while a scan's `on_commit` starts `start_vectors`: that call
  then only sets `_rescan`; check that no pass is lost (a test that scans during
  `embed_now`). If the lock shape cannot do it simply, stop and report.
- Reports contain page text: they go only under `DATA_DIR`; never log titles or text.

## What the owner can use
Nothing new on screen yet; Claude runs the evaluation after review and the defaults
change in `8-7b`. `PV_ANSWER_MODEL` already works in `.env`.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; spec and
code names match; one commit `feat(assistant): evaluation command and per-machine
models` (no push).

## Review
Round 1 (Claude, 2026-12-17). Spec updated for what the build settled (`:local` model
names, PUBLIC-only `embed_now` with `defer_vectors`, the visibility re-check, the guards
and their texts); keep those. Fix the items below, one test per item first.

1. **Important**, `evaluation.py:382`: `if not (gathered.sources or gathered.facts)`
   sends facts to the writer when no chunk was found; the answer job ends `no_sources`
   there (`answers.py:294`). A `page` question on an empty stub page then "passes" in the
   evaluation while the owner sees "Không tìm thấy nguồn nào…". Fix: `if not
   gathered.sources:` (spec → The command, step 3); add a `run_question` test for the
   `no_sources` branch (writer not called).
2. **Important**, `evaluation.py:328-331`: `except Exception: visible = False` hides any
   error (a bug, "database is locked" during a long run) as "Nguồn thay đổi…", so a run
   looks like a model scoring 0. Remove the try/except and let it surface (the command
   then stops before writing a report, which is already fail-closed).
3. **Important**, `evaluation.py:140` and `:167`: `page` and every `expect` reference are
   looked up as typed; `Page.path` and titles are stored NFC. A file saved with
   decomposed Vietnamese (Unikey "Unicode tổ hợp") gets "không thấy trang …" for a page
   that exists. Fix: `normalize("NFC", …)` on `page` and each reference before lookup;
   test with an NFD path and an NFD `entry:` title.
4. **Important**, `evaluation.py:379-380`: a failed query embedding (`WordsOnly.FAILED`)
   is recorded as "Ollama báo lỗi khi viết câu trả lời (mã {status})…". Use the spec
   text "Ollama báo lỗi khi tính vector (mã {status}). Chạy lại sau." (spec → step 4);
   update `test_evaluation.py:390`.
5. **Important**, `assistant_eval.py` output: the first line reads "Quét Ideaverse:
   Ideaverse: …". Print the scan message alone (spec → Texts → Progress, changed).
6. **Important**, `evaluation.py:528-550` (`.md` report, read by Claude to choose
   models): `by_kind` renders as `<QuestionKind.FACT: 'fact'>` and times are raw floats.
   Use the kind values as keys and round every `*_seconds` to one decimal in both
   reports.

Nits (fix while there): `evaluation.py:249` strip leading spaces before the markdown
line check ("  - a" counts); make `_NO_TEXT` and `_problem_text` public in `answers.py`
instead of importing private names; drop the `check_visibility` call at the end of
`run_question` (the command's final re-check in one transaction is the one that counts;
keep its test there); add the test of one PUBLIC and one NSFW entry sharing a title →
`entry:<title>` resolves to the PUBLIC one with no "có nhiều mục" problem.
