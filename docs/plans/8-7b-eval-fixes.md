# Plan 8.7b — fixes from the evaluation (`assistant`)

Spec: [modules/assistant.md](../modules/assistant.md) → Slice 7b (rules 1–5), Slice 7 →
Results (why), Slice 6 → Texts → Facts (the new fact text; copy it exactly).

## Goal
Answers use `qwen3.5:4b` by default, "Hỏi về trang này" tells the model which page it is
asked about, leaked reasoning never reaches the answer text, and the evaluation command
scans Ideaverse before it checks the question file.

## Approved ask-first items
None needed: no migration, dependency, endpoint, sync or privacy-rule change. The model
choice is the measured result (spec → Results, owner rules of 2026-12-17).

## Settled with this plan
- **config/settings/base.py**: `ANSWER_MODEL = "qwen3.5:4b"`. **.env.example**: the
  comment above `# PV_ANSWER_MODEL=` says `Default: qwen3.5:4b`. Any test or fixture that
  names `qwen3:4b` as the default follows.
- **prompts.build_messages(question, sources, facts, *, page_title: str | None = None,
  system: str = SYSTEM_PROMPT)**: when `page_title` is given, append the block
  `f"Trang đang hỏi: {page_title}"` right before `f"Câu hỏi: {question}"` (same
  `"\n\n"` joining as the other blocks). Without it the message is unchanged.
- **answers.py** (the `build_messages` call in the job, now line ~301): pass
  `page_title=job.page_title`.
- **evaluation.py**: `Question` gains `page_title: str | None` (after `page_id`);
  `_page_id` becomes `_page(path) -> tuple[UUID, str]` returning the visible page's pk
  and title (same PUBLIC lookup, same error text); `_source_id` keeps using the pk only;
  `run_question` passes `page_title=question.page_title` to `build_messages`.
- **retrieval._facts**: the `else` branch (no chapter in Cốt Truyện) writes
  `f"Cốt Truyện chưa có chương nào, nên chưa biết {title} xuất hiện lần đầu ở chương nào."`
  Nothing else in `_facts` changes; the "Tra cứu trang này" panel is untouched.
- **prompts.parse_answer**: after `_THINKING.sub`, if `"</think>"` (case-insensitive) is
  still in the text, keep only the text after its last occurrence, then go on as now.
  One small module constant or `re` call; no new function needed unless it reads better.
- **management/commands/assistant_eval.py** `handle` order: guard → read the question
  file → read the prompt file (if any) → `_report_dir()` → scan Ideaverse (with its
  output line) → load and select questions (problems + stop text, exit 1) → vectors →
  loop. Error texts unchanged.

## Tests first (one line per rule)
- `build_messages(..., page_title="Trang A")`: user message ends with
  `"Trang đang hỏi: Trang A\n\nCâu hỏi: …"`; without `page_title` the message is
  byte-for-byte as before.
- Answer job asked with `page_id`: the writer (fake from `tests/ollama.py`) receives the
  page's title in the user message; a job without a page has no "Trang đang hỏi" block.
- Evaluation `page` question: `Question.page_title` is the page's title; the fake writer
  receives it; other kinds have `page_title=None`.
- `_facts` with no chapters: the exact new text with the page's title.
- `parse_answer`: `"reasoning…</think>Đáp án [1]"` → text "Đáp án " + citation 1;
  `"<think>a</think>b</think>Đáp án"` → "Đáp án"; text without any tag unchanged;
  `"<think>only"` → empty as now.
- Evaluation scoring on a thinking-only reply: words found only in the reasoning do not
  count (`words` < 1, not passed).
- Command: on a database never scanned (fresh test DB, made-up vault), a file whose
  `page` question names a vault page loads and runs (the scan ran first); a bad file
  still prints its problems and the stop text after the scan line.
- Settings default: `ANSWER_MODEL == "qwen3.5:4b"` when `PV_ANSWER_MODEL` is unset.

## Not in this slice
Streaming display of a thinking-only model (spec → known limit); a deterministic
"chưa canon" line in the answer text (the source list shows it); page structure of the
vault (c02); the desktop's model (decided at its setup).

## Done when
- `uv run python scripts/check.py` passes (full gate).
- The owner can ask "Hỏi về trang này" on a character page and the prompt names it
  (shown by the tests above; Claude re-runs the page questions after review).
