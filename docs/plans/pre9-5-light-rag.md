# Plan pre9-5: lighter answers

**Goal.** Hỏi trợ lý takes less video memory and answers faster on the desktop, with the
same answers. Two settings of the Ollama requests change, and the prompt gets a size limit.
The spec is updated already. No new dependency, no migration, no change to what any mode
sees, no new text for the owner.

Read in `docs/modules/assistant.md`: Slice 3 → Vectors ("Where the embedding model runs");
Slice 6 → The writer ("Context size") and Prompt ("Size"); Slice 7 → What is measured
(`cut`). Rules: `coding-principles.md`, `privacy.md`, `backend.md`, `testing.md`.

## 1. A smaller context (`apps/assistant/adapters.py`)
- `NUM_CTX = 6144`. `evaluation.py` already uses the constant.
- Tests: the exact request body in `test_answer_writer.py`; the `cut` test in
  `test_evaluation.py` uses `NUM_CTX`, not a number.

## 2. The prompt stays within it (`apps/assistant/prompts.py`, `retrieval.py`)
- A pure function in `prompts.py` takes the question, sources, facts and page title and
  returns the sources and facts that fit, by the spec's weight and order. It measures the
  text `build_messages` really makes (share the code that builds the user message; do not
  write the format twice).
- `gather_sources` applies it before it builds `Gathered`, so the sources shown, their
  numbers, `revisions` and the prompt agree. `answers.run_answer` and
  `evaluation.run_question` need no change of their own.
- Tests first: under the limit → nothing changes; just at the limit and one over; a long
  last source left out while the numbers 1…n stay unbroken; several left out; the first
  source is kept even when it is too heavy alone; facts cut from the last line only when
  one source is left; a CJK character weighs 3 and a Vietnamese letter 1 (precomposed, NFC);
  a question of 500 characters and a page title count. A hypothesis property: the result
  is a prefix of the sources and of the facts, and it fits unless only the first source
  and no fact is left. Through `gather_sources`: a left-out source is in neither `sources`
  nor `revisions`, and a later change to that chunk does not hide the answer.

## 3. Questions embedded on the CPU (`apps/assistant/adapters.py`)
- `query_embedder()` beside `default_embedder()`: the same `OllamaEmbedder`, with the
  request options `{"num_gpu": 0}`; without `OLLAMA_URL`, `UnconfiguredEmbedder`. Give
  `OllamaEmbedder` the options through its constructor (keyword-only, none by default: then
  the body has no `options` key, as today). The `Embedder` protocol does not change.
- Used wherever a question or a search text is embedded: `answers._spawn`, the search in
  `api.py` and `admin.py`, and the questions of `assistant_eval`. The index
  (`vectors.py`, and `embed_now` in `assistant_eval`) keeps `default_embedder()`.
- Tests: the request body with and without the options; the search API, the admin search
  and an answer send `num_gpu` 0, an index run and `embed_now` do not (the local Ollama
  stub records the bodies). Update fakes that replace `default_embedder` where the query
  one is now used, in the canary scan too.

## Checks
`backend/apps/assistant/tests`, `backend/tests/test_architecture.py`, the canary probes
of the assistant (`-k assistant`), and the light steps of `check.py`. Tests that need a
local socket (the Ollama stub) cannot run in the sandbox: list them in the report.

## Done when
All of the above is built, the tests that can run pass, and the report lists the rest.
Claude then runs the full gate and asks the real models the same questions before and
after (speed, memory, same passes).
