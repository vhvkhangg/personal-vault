# Plan: summary, ideas and stages of a story or film

**Goal**: a story and a film have "Tóm tắt" and "Ý tưởng để học" of the whole work, and "Giai đoạn": named stretches with a range and a summary of their own.
Spec, read first: `docs/modules/work-parts.md` (Data; Rules → stages, every write; Services; API; Admin with its texts; Where it all goes; Privacy); `docs/modules/vault.md` → Phase 3 — Work. **Not in this plan**: "Tóm tắt bằng AI" (the page, the text, the import).
Patterns: `fiction.Chapter` and `film.Episode` with their admin, sync and tests (a piece with its own `rev`), `WorkRunAdmin` in `vault/admin_runs.py` (an admin of `vault` opened from a work's page), `review` (a text of `Work`).
Approved by the owner (2026-12-28): the spec; stages as sync records of their own (the content of the bundles changes; no real data exists). No new dependency.

## Code
- `vault/models.py`: `Work.summary`, `Work.ideas` (as `review`), in `WORK_FIELD_ORDER` after `review`. `vault/services/works.py`: both in `WorkData`, `work_data`, `_work_values`; its `_text` becomes `shared.text.clean_multiline`, so `review` too keeps `\n` when a page posts `\r\n`. `WorkArc(EntryPiece)` with the fields, checks and unique name of the spec. `Work` says its words as class attributes (`group_word`, `part_word`: "quyển"/"chương", "mùa"/"tập"), so `vault` names no module. One migration in `vault`, `fiction` and `film` each.
- `shared/work_place.py`: reading one end of a range for a story and for a film, and showing a range (the forms of the spec, with " → " or " - "); reading back what is shown gives the same range. The rule of an "Đến" that says less than "Từ" is one function for the boxes and the shown form. Side stories are refused as an end.
- `vault/services/arcs.py`: `add_arc`, `update_arc`, `remove_arc`: only for an entry that is a work (else the entry is not found); name as `normalize_name` compares names, one per work; both ends or none, same kind of end, in order. The work is not stamped; its index is rebuilt.
- `vault/selectors/arcs.py`: `list_arcs`, `get_arc`, by mode, in the order of the spec; the range text beside them.
- API: `summary` and `ideas` in the schemas of stories and films (in, patch, out); the routes of the stages under `/api/entries/{id}/arcs` and `/api/arcs/{arc_id}`, ends as `{group, number}` or null.
- Admin: the work pages in the order of the spec ("Chương hay"/"Tập hay", "Tóm tắt", "Ý tưởng để học", "Giai đoạn"; the first and the last only on the change page); `WorkArcAdmin` (stale protection, back to the work, "Lưu và thêm mới" keeps it, the filter of the work, "Từ" and "Đến" typed, the work's own help text). It reuses what the pages of chapters and episodes share.
- `search_sources.py` of both modules: `summary`, `ideas`, names and summaries of stages. `chunk_sources.py`: `summary`, `ideas`, stages with their range; the summary of a chapter or an episode stays out.
- Sync: `register_together` for the four columns of a range, registered from `sync` (`vault` may not import it); `RECORD_LABELS` "Giai đoạn"; the name in "Bản cũ" ("Tên truyện – Đại hội tông môn"); `SYNC_TABLE`, `NO_EDIT_CHECK`; the three services in `test_outbox_complete._steps`. Export and import of the tables do not change.

## Tests first
- Range texts: every form of the spec read and shown, story and film; `4` for a film is season 1; `Mùa 2 tập 4` to `9`, `Quyển 3` to `5`, `Quyển 3 chương 2` to `chương 8` and to `Quyển 4 chương 1`; film numbers 0 and 32,768; refused: one end only, a number at one end only, the wrong way round, a side story, volume 501, `abc`. Property test: read(show(x)) is x.
- Stages: add, change each field, remove; the same name in other letters or accents as names are compared; free in another work; 201 characters, only signs, null; overlap and gaps accepted; order with ties and those without a range last; a wallet or a person as the entry is "not found"; no write for no change; the work keeps its `rev`.
- `summary`, `ideas`: create, change, null refused, NFC and trimmed; one stamp per change; saving a page with the same two lines in `\r\n` writes nothing (`review` too).
- Admin: add a stage from the story's and from the film's page, back there after saving and deleting; the lines "Đại hội tông môn (chương 40 → 62)" and one without a range; what was typed stays after a refusal; a stale form refused; `<b>` escaped; the order of the fields; labels and help in Vietnamese, starting with a capital.
- API: the routes; ends in and out as in the spec (whole volume, no volume, both null refused); wrong types 422, refused values 400; hidden, trashed and missing works answer alike (404) for every read and write.
- Search and chunks: each text found, gone after removal or change, also on the receiving machine; the summary of a chapter is found by the search and is not in the chunks.
- Sync: a stage travels alone; two machines change two stages: no conflict; one stage: the range is one choice; the same name added on both: held, applied once one is renamed; a stage deleted there and edited here, and a work purged there with a stage edited or added here: both orders of arrival, both choices, the conflict that is held asserted; a work only trashed there takes the stage's edit; keeping the work sends its stages again. "Bản cũ" brings a stage's summary and a work's ideas back, refuses a name taken meanwhile, only shows a deleted stage, and counts the stages of a purged work.
- Canary: a stage, `summary` and `ideas` with the canary for normal, NSFW and trashed works; probes for the routes and admin pages (add with `?entry=` of a hidden work against a missing id, "Bản cũ"); property test "PUBLIC equals without hidden works" for `list_arcs`.
- Migration: a story and a film before keep everything, the new texts empty.

## Checks to run
The tests of `vault`, `fiction`, `film`, `shared`, `portability`; `assistant/tests/test_entry_chunks.py`; in `backend/apps/sync/tests` the tests of chapters and episodes, the new one, `test_round_trip`, `test_pick_fields`, `test_comparison`, `test_take_back`, `test_old_versions`; `backend/tests/test_*.py`; the canary scan with `-k "fiction or film or arc or entries or search"`; the light `check.py` steps.

## Done when
Every rule and text named above has a passing test and no privacy, sync or deletion rule lost one. No existing migration is changed. A behaviour the spec leaves open: stop and report.
