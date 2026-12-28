# Plan: episodes with a mark, a note and a summary

**Goal**: an episode of a film gets what a chapter of a story has (name, "Có đoạn hay" with a note, summary), its own page in the admin and its own sync record. Written on top of the chapters slice; **do as it does, reuse its code**.
Spec, read first: `docs/modules/work-parts.md` (Data; Rules → mark and note, every write; Services; Admin and its texts for episodes; Where it all goes; Privacy); `docs/modules/film.md`. **Not in this plan**: `Work.summary`, `ideas`, `WorkArc`, "Tóm tắt bằng AI"; films have no progress.
Pattern for every layer: `fiction.Chapter` (`models.py`, `services.py`, `selectors.py`, `admin/chapters.py`, `chunk_sources.py`, `search_sources.py`) and its tests (`fiction/tests/test_chapters*.py`, `sync/tests/test_chapters_sync.py`).
Approved by the owner (2026-12-28): the spec; episodes as sync records of their own (the content of the bundles changes; no real data exists, nothing is converted, an old bundle is not read). No new dependency.

## Code (`backend/apps/film/`)
- `models.py`: `Episode(WorkPart)`: `film`, `season`, `number` and their constraints stay, with the texts of the spec; the mark-and-note check; ids kept. One migration (a `rev` per row: new values, not one shared default).
- `services.py`: `add_episodes` (returns the added; each one `insert_record`, the index rebuilt once), `update_episode` (all fields; a number or season the film already has: the text of the spec), `remove_episode`. None stamps the film, so `now` goes from the three and from their callers.
- `selectors.py`: `list_episodes`, `get_episode`, `marked_episodes`, episodes per season with how many have something written.
- `api.py`, `schemas.py`: `PATCH` with the six fields; `EpisodeOut` gains `marked`, `note`, `summary`; a wrong type 422, a refused value 400.
- Admin (a package as `fiction/admin/`): `EpisodeAdmin` with stale protection; the add page is a range (Phim, Mùa, Từ tập, Đến tập), the change page is one episode; back to the film after saving and deleting; the filters "có đoạn hay" and the film. On the film's page after "Nhận xét": "Tập hay", then the seasons with "Xem" and "Thêm tập".
- Labels declared in a form start with a capital, as the model's do (seen in the app: "số chương", "tiến độ", "trạng thái", "quyển", "số", "tên chương" beside "Định dạng"): fix them on the story, chapter and film pages, with one test over every admin form that a label starts with a capital.
- What `ChapterAdmin` and `EpisodeAdmin` (and the two forms) do alike goes to one place in `vault` when it changes for the same reason (return to the work, mark and note in the form, "Lưu và thêm mới" keeps the work); no flag parameters. `ChapterAdmin` keeps its behaviour and its tests.
- `search_sources.py`, `chunk_sources.py` ("Mùa 1 tập 3 · tên": note, marked ones only). `show_episode(season, number)`, "Mùa 1 tập 3", in `shared/work_place.py`.
- Sync: `register_together` for (marked, note) and (season, number); `RECORD_LABELS` "Tập"; the name in "Bản cũ" ("Tên phim – Mùa 1 tập 3"; let the model say its place instead of a test of its columns); `SYNC_TABLE` RECORD; `NO_EDIT_CHECK` for `film.episode`, and the reason of `film.film` without its list.

## Tests first
- Episodes: a range adds only what is missing, each with its own `rev` and change; the film keeps its `rev` and gets no change; 500 at most, 501 refused; one rebuild of the index per call. Every field changed; a number taken in the season refused, free in another season; the mark and note rules as for a chapter; null, 201 characters, season or number 0 refused; no write for no change.
- Admin: the walk-through 3 for a film; a range of 12, one alone, nothing new, a refused range keeping what was typed; "Mùa 1: 12 tập · 2 có ghi chép"; "Tập hay" links; back to the film after saving and deleting; `<b>` escaped; a stale form refused; labels in Vietnamese; Enter saves.
- API: the routes, wrong types, nulls; hidden, trashed and missing films answer alike (404) for every read and write.
- Search and chunks: name, note and summary found, gone after removal, also on the receiving machine; a summary is not in the chunks.
- Sync: an episode travels without its film; two machines change two episodes: no conflict; one episode: choices per field; the same number on both: held, applied once one is deleted; a film purged there with an episode edited here, both orders and both choices; "Bản cũ" of an episode brings its note back.
- Tests that used episodes as a list that travels with its entry (`laptop.py`, `test_backup_copy`, `test_take_back`, `test_take_back_page` "Bản cũ" with "Tập", `test_outbox_complete`) keep what they prove with another list (names, tags or a story's runs); none is dropped.
- Canary: note and summary with the canary in episodes of normal, NSFW and trashed films; probes for the routes, filters and the admin pages (add with `?film=` of a hidden one against a missing id, "Bản cũ"); property test "PUBLIC equals without hidden films" for the episode reads.
- Migration: a film with two episodes before: both there after, ids and names kept, two different `rev`.

## Checks to run
The tests of `film`, `fiction`, `vault`, `shared`; `assistant/tests/test_entry_chunks.py`; in `backend/apps/sync/tests`: `test_chapters_sync`, the new one, `test_round_trip`, `test_apply`, `test_resolve`, `test_pick_fields`, `test_comparison`, `test_backup_copy`, `test_take_back`, `test_take_back_page`, `test_old_versions`; `backend/tests/test_*.py`; the canary scan with `-k "film or episode or chapter or search"`; the light `check.py` steps.

## Done when
Every rule and text named above has a passing test and no privacy, sync or deletion rule lost one. No existing migration is changed. A behaviour the spec leaves open: stop and report.
