# Plan: summaries written by an AI, copied out and read back in

**Goal**: on a story's or film's page the link "Tóm tắt bằng AI" opens one page: a text to give an AI chat, a box for its answer with a preview, and a file with every summary written so far.
Spec, read first: `docs/modules/work-parts.md` → "Summaries with an AI" (all of it: both texts, the reading rules, the preview, every message), Rules → stages and volumes, Where it all goes, Privacy; `docs/modules/portability.md` → the messages it points to. The app sends nothing anywhere: the owner copies.
Patterns: `portability/admin_views.py` (upload, preview, confirm, the waiting file in the session, 30 minutes), `portability/services.run_import` (fingerprint, one transaction), `portability/importers.py` (Registry).
Approved by the owner (2026-12-28): the spec. No new dependency, no migration, no change of the sync content.

## Code
- `portability/summaries/` (a package, no file over 400 lines):
  - `works.py`, Pattern: Registry/Strategy. `WorkText`: what a module says about its works: the words (truyện/phim, chương/tập, the section "Từng chương"/"Từng tập", the example lines), the line under the title (other names, authors or directors, by mode), its places in order with title and summary, reading and showing a place, the places between two ends, the first filled "Từ" and "Đến", and writing one summary (adds the piece when it is missing). `fiction` and `film` register theirs in their `apps.py`; portability imports neither.
  - `text.py`: pure. The two texts of the spec, the export of everything (both together, without the instructions), and `read_answer(text, words)` → items or errors with their line. What the export writes, reading gives back.
  - `selectors.py`: `preview_summaries(entry_id, *, mode, text)` → one row per item with text: key, what it is called, state (Mới, Thay, Giống), what stands now, what comes, plus the warning about the name, the errors, the counts and a fingerprint (mode, work, text, and the stored text and `rev` of everything a row touches).
  - `services.py`: `import_summaries(entry_id, *, mode, now, text, chosen, fingerprint)`: checks again inside one transaction; another fingerprint raises with the new preview; writes through `vault.update_work` by the module's own service, `add_arc`/`update_arc` and the pieces' services; the index of the work is rebuilt once (the piece services get a way to leave it to the caller: a context in `vault/indexing.py` that collects the entries and rebuilds each at its end, nested ones included, nothing rebuilt when the transaction fails).
- Admin: `/admin/summaries/<uuid>/` (page, preview, confirm, cancel), `…/text/` (the file `tom-tat.md`), `…/export/` (the file of what is written). GET changes nothing. The page has the three boxes, "Từ" and "Đến" typed and kept in the POST; a button "Chép" beside the text (a small static script as the admin has; without it the text can still be selected). The pasted text stays in its box after an error. File names never hold a title; every page `no-store`.
- The waiting text is bound to the work's id and the mode, apart from the waiting file of an import; under another work or mode it is as if there were none, and a GET of the page without a fitting one shows nothing of it.
- The link on the change pages of stories and films, after "Giai đoạn".

## Tests first
- Text: "Từng chương" and "Cả truyện" word for word for a story, one in volumes, a film with two seasons and a film without episodes; which one is chosen first; the first filled "Từ" and "Đến" (none written, 1–20 written, all written, count unknown, a volume of 0, no place at all); 200 accepted, 201 and the wrong way round refused; side stories inside the range; a name with `#`, a line break or `*` cannot make a heading.
- Round trip (hypothesis): any summaries, ideas and stages exported and read back give "Giống" for each item.
- Reading: each rule of the spec: text above `# `, a code fence, section names in any case and order, a missing section, empty headings change nothing, `####` is text, ideas keep their `###` with text only, the untouched example skipped, a chapter not there yet, an episode not there yet, a name of a chapter written or left out, a stage by name with and without a range; CRLF, NFD Vietnamese, a BOM; each error with its line number and its text; the same item twice.
- Preview and import: the order Thay, Mới, Giống; ticks; "{n} mới · {n} thay · {n} giống."; the name that does not fit warns only; nothing ticked, everything the same; only the ticked ones are written, "Đã nhập {n} mục."; a chapter changed in between shows the new preview and writes nothing; one failing item writes nothing at all; marks, notes and progress untouched; one change per record, one rebuild of the index for 200 chapters; the story is stamped only when its own texts change.
- Page: walk-through 6 of the spec from the first text to the second go ("Từ" 21, "Đến" 40) and "Cả truyện" at the end; paste or file, both, neither, too large, not UTF-8, no longer waiting, cancelled; `<script>` in an answer escaped in the preview; labels in Vietnamese.
- Privacy: the page, both files and every POST of an NSFW, trashed and missing work answer 404 alike without the PIN; a text read with the PIN is gone for a session without it, and under another work; an NSFW author of a normal work is not in the text in PUBLIC mode and is with the PIN; ids and counts only in the logs; probes and canary for the three addresses.

## Checks to run
The tests of `portability`, `fiction`, `film`, `vault`; `backend/tests/test_*.py`; the canary scan with `-k "summar or admin or import or export"`; the light `check.py` steps.

## Done when
Every rule, text and message of that spec part has a passing test. A behaviour the spec leaves open: stop and report.
