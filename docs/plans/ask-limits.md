# Assistant: limits of a question (only canon, words a source must or must not have)

Goal: on "Hỏi trợ lý" and in the API the owner limits what the model reads; what a limit leaves out never reaches it.
Spec: `docs/modules/assistant.md` → "Limits of a question" (all of it), and from Slice 6 only "Sources", "Admin pages", "API".
No migration, no dependency, no change of the search, the lookup, the prompt or the evaluation.

## Change (`backend/apps/assistant/`)
- `retrieval.py`
  - `SourceLimits` (frozen dataclass: `only_canon: bool = False`, `must_have: tuple[str, ...] = ()`, `must_not_have: tuple[str, ...] = ()`; property
    `text`: the "Giới hạn: …" sentence, `""` without limits), `NO_LIMITS = SourceLimits()`; `gather_sources(…, limits: SourceLimits = NO_LIMITS)` → `_selection(…, limits=…)`, both times.
  - `_pages(…, only_canon)` keeps only `Canon.CANON` then. In the page branch the related pages go through it, so sources and `_facts` follow;
    the page asked about not canon (`canon_of` not `CANON`) with `only_canon` → an empty `Gathered()`, as for a page that is gone.
  - Words, general branch only: one private function takes the candidate chunks **before** `.exclude(body="")` and returns the `page_id`s that pass; the candidates are
    then filtered by them. Per `page_id`: title, each `path`, and the bodies joined in `order` with a space; each `normalize_name`d and searched apart (a phrase never spans title and body).
    A phrase matches as `f" {phrase} " in f" {text} "`, or as a plain substring when `has_cjk(phrase)`. No words → no such query at all. Never build SQL from the words.
- `answers.py`
  - `start_answer(…, limits=NO_LIMITS)`: clean each word (`normalize("NFC")`, inner spaces collapsed), drop empty ones and repeats (same `normalize_name`; the first spelling stays), then check; `AnswerJob.limits` (after `cancel`, with a default).
    Order of checks: question, words (letter or digit; over 200 characters joined by commas), then the page (404 as now), words with a page, page not canon. All but the 404 raise `InvalidQuestion` with the spec's texts. All before the busy check.
  - `state_text` of `no_sources` with any limit: the spec's two texts (with words, or only canon). Without limits unchanged. `run_answer` passes `job.limits`.
- `schemas.py`, `api.py`: the three fields in `AnswerAskIn` (all optional) and `AnswerOut`.
- `admin.py` `ask_view`: reads `only_canon`, `must_have`, `must_not_have` from the POST (words split on `,`), passes them on; every refusal shows the form again with everything as typed. GET `?from=<uuid>`: the form filled from
  `answers.get_answer` (question, scope, limits joined by ", ", page); unknown, not readable or not a UUID → the empty form. The filled form posts to `ask/` or `ask/?page=…`, never with `from`.
- `ask.html`: between "Hỏi về" and the button: the box, then (not on a page) the two lines, `maxlength="200"`, `autocomplete="off"`, each with a real `<label>` and its help tied by `aria-describedby`; texts from the spec, a page has its own help for the box.
- `answer_part.html`: the limits sentence first; when not running, "Sửa câu hỏi này" (`ask/?from=<job id>`) beside "Hỏi câu khác", which stays as it is (its `data-next-question` too).

## Tests (first)
`test_retrieval.py`
- Only canon: `CORE/`, `IDEAS/`, `SANDBOX/`, a story → the idea pages are no source, the story and `CORE/` are; 8 better-matching idea chunks do not push a canon one out (limit before ranking). Without the limit: as today.
- Only canon about a page: a linked `IDEAS/` page is neither source, nor in the fact "Trang liên quan một bước", nor in `fact_pages`; the first appearance and its citation stay. The page itself in `IDEAS/` → an empty `Gathered`.
- Matching, one table (phrase, text, found): `linh văn` in "Linh văn cổ", "LINH-VĂN", "linh\nvăn", decomposed (NFD) text; not in "linh hồn", "văn linh", "linh vănn"; `linh van` not in "linh văn"; `HE` not in "she"; a Chinese phrase inside unspaced Chinese text; a phrase half in the title and half in the body is not found.
- As a whole: both must-have words in two different sections of a page → kept, and its chunks without the words can be sources; one missing → left out. Must-not in one section → no chunk of that page. Story with the tag Ngược and a review without the word, must-not `ngược` → none of its chunks.
  A must-not word only in the title, only in a heading, only in a page's chunk with an empty body: left out. A phrase cut between two chunks of a long section is found (both kinds of limit).
- Together with scope and with a tag in the question. Embedding is still called once, outside the transaction; a page that gets a must-not word while the embedder runs is no source.
- A must-have word that only an NSFW entry (and its leftover chunk) has gives the same `Gathered` as a word nobody has.
`test_answers.py`
- API: the three fields go in, come back cleaned (`" linh  văn "` → `linh văn`; empties and repeats dropped); defaults without them. 422 with the exact text: `!!`, 201 characters, words with `page_id`, `only_canon` on an `IDEAS/` and on a `DOCS/` page. Exactly 200 passes. 404 for an unknown page still comes first over the last two.
- `no_sources` texts: only canon; words; both; without limits unchanged. The writer is not called.
- The words are in no log line (as the test for the question does).
`test_ask_admin.py`
- The form has the box and lines with labels, help and `maxlength`; on a page only the box with its own help. Posting them shows "Giới hạn: chỉ canon; phải có “linh văn”, “Bạch Lão”; không có “ngược”."; no limits → no such line.
- Each refusal keeps question, scope, box and both lines as typed. "Sửa câu hỏi này" is absent while running, there on done, no_sources, failed and stopped; its form holds everything, HTML-escaped, with the page's too; no word in any URL; an unknown id, a non-UUID and an answer hidden since → the empty form.
Canary (`backend/tests/canary/`): two probes of POST `/api/assistant/answers`, question `NORMAL_MARKER`, one with `must_have` and one with `must_not_have` = the canary; blank only the echoed input fields, nothing else.

## Checks to run
The assistant tests, `backend/tests/canary`, `test_architecture.py`, `test_owner_text.py`, the light steps of `check.py`.

## Ask-first items
None needed.

## Done when
All tests above pass and only `backend/apps/assistant/` and `backend/tests/canary/` changed.
