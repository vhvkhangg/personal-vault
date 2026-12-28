# Plan: chapters of a story, volumes and chosen progress

**Goal**: the owner chooses "Tiến độ" from the story's chapters (volumes included), moves on with one button, and keeps a name, a mark with a note and a summary for a chapter.
Spec, read first: `docs/modules/work-parts.md` (How the owner uses it 1–5; Data; Rules → list, volumes, progress, mark and note; Services; Admin and its texts for chapters and progress; Where it all goes; Privacy). **Not in this plan**: episodes (next plan), `Work.summary`, `ideas`, `WorkArc`, "Tóm tắt bằng AI".
Read as patterns: `Credit` (model with `rev`, services, admin opened with `?work=`), `WorkRunAdmin` (back to the story after saving and deleting), `finance.WalletCheck` (a record that belongs to one entry).
Approved by the owner (2026-12-28): the spec; dropping the typed `progress` (destructive migration, no real data: nothing is converted); chapters as sync records of their own. No new dependency.

## Code
- `backend/shared/work_place.py` (pure): `PlaceKind` (chapter, extra), frozen `Place(group, kind, number: Decimal)`, `read_place(text)`, `show_place(place)`, `place_order(place)`: every form of the spec, NFC, any case, spaces free; no trailing zeros shown; an unreadable text or a number out of range raises `ValueError`.
- `vault/models.py`: abstract `WorkPart` (fields of the spec; check: a note only with the mark). `vault/services/parts.py`: `clean_part(changes, *, current, …)`, the rules every piece keeps (title, note sets the mark, mark off with a note refused, trimmed NFC). Texts that name "chương" or "tập" come from the module.
- **Search index of a piece**: `WorkPart` inherits an abstract `EntryPiece` (`rev`; the later stages will too). One function in `vault/indexing.py` rebuilds the entry of a piece, found with `dependents.entry_link`; the piece's services call it after each write, `replica.write_received` and `delete_received` for an `EntryPiece` (read the entry id before deleting). It covers search and the assistant's chunks.
- `fiction/models.py`: `Chapter`; on `Fiction` `volume_chapters`, `progress_volume`, `progress_kind`, `progress_number` with their database checks; `CHAPTERS_MAX = 20_000`. One migration.
- `fiction/services.py` (a package when past 400 lines): `add_chapter`, `update_chapter`, `remove_chapter` (`insert_record`, `save_record`, `delete_record`; the story is not stamped), `next_chapter`; volumes and count in `_cleaned_own`; `progress` in services is a `Place` or None.
- `fiction/selectors.py`: `list_chapters`, `get_chapter` (`visible_children`), `chapter_choices(story_id, *, mode)`, `marked_chapters`. The next place is worked out from `chapter_choices` in one pure function.
- `api.py`, `schemas.py`, `config/api.py`: the routes and shapes of the spec; a number is a JSON number out and in; a wrong type 422, a refused value 400, never 500.
- Admin: the story form (typed field or select, "Số chương từng quyển", the button "Sang chương tiếp theo", which saves the page and then moves; an invalid form moves nothing; at the end the page is saved and the text shown), "Chương hay", "Các chương"; `ChapterAdmin` with stale-form protection. "Lưu và thêm mới" keeps the story chosen. `Work` and film pages do not change.
- "Các chương" reads "120 chương · 8 có ghi chép", "3 quyển · 37 chương · 8 có ghi chép", "Chưa có chương nào" when the list is empty.
- Export and import ("Tiến độ" as the spec; "Số chương" 0–20 000; the volumes are not in the table); `search_sources.py` (names, notes and summaries of chapters); `chunk_sources.py` (the notes of marked ones, as lines "Chương 12 · tên": note).
- Sync: `register_together` for (volume_chapters, chapter_count), the progress columns, (marked, note) and (volume, kind, number); `RECORD_LABELS`: "Chương"; a decimal on the conflict and "Bản cũ" pages without trailing zeros; the name of a chapter in "Bản cũ" (`old_versions._name`): the story's, then its place; `SYNC_TABLE`; `NO_EDIT_CHECK` with its reason.

## Tests first
- `shared`: every readable form; 0, 15.50 → 15.5; refused: empty, `abc`, -1, three decimals, 100000, `Quyển 0`, `Quyển 501`; read(show(x)) is x (hypothesis).
- List: count only; rows only; both without doubles (row 12 inside 120); 15.5 between 15 and 16; 0 first; a row past the count; side stories after the chapters of their volume, those without a volume last; volumes `12, 10, 15` and one of 0.
- Volumes: the sum in `chapter_count`; the count alone refused; the same count accepted; emptied keeps it; 501 volumes, a total over 20 000, text that is no list refused; create with both.
- Progress: chosen, typed, outside the list kept and among the choices; both or none in the database; lowering the count and removing the row leave it; status, runs and rating untouched. Next: nothing chosen, inside, across volumes, from 15 to 15.5 when it is a row, to the side story, at the end, current place not in the list; count unknown: from nothing, 15 (no row, then with a row 15.5), 15.5, and with a row for 12 only the field is still typed; a volume of 0.
- Chapters: add, change every field (the number too), a double refused with its text (add and change), note sets the mark, mark off with a note refused, note emptied with the mark off accepted, null for each refused, 201 characters, no write for no change; the story keeps its `rev`.
- Walk-throughs 1–5 through the admin page; what was typed stays after a refusal; back to the story after saving and deleting; `<b>` in a name and note escaped; a stale form refused; the page of a story with 20 000 chapters opens.
- API: each route, wrong types, nulls. Import: each form of "Tiến độ", its error, "Số chương" 20001. Export: the four shapes.
- Search: a story is found by a chapter's name, note and summary; no longer after the change or removal; also when that arrives by sync (write and delete).
- Sync: a chapter travels alone (the story is not in the bundle); each machine changes another chapter: no conflict; both change one: choices per field; the same chapter added on both: a clash that is held, applied once one is deleted; a story **purged** there while it or a chapter of it was edited here, in both orders of arrival and with both choices, and "Giữ bản máy này" sends the chapters again; one only put in the trash there: the chapter's edit applies; "Bản cũ" brings back a chapter's summary; purging a story takes its chapters.
- Privacy: a chapter of an NSFW, a trashed and a missing story answer alike (404) for every read and write; canary: chapters of a normal and of NSFW stories with the canary in name, note and summary; probes for every route, filter and admin page; property test "PUBLIC equals without hidden stories" for `list_chapters`; no count of a hidden story anywhere.
- Existing tests that follow: `test_a_pick_takes_every_field_that_goes_with_it` uses `note` as the field outside a group (take another name); the migration test of films reads `progress` through the state of that migration, not today's model; `test_entry_chunks.py`.
- Migration: a story with an old progress before: afterwards there, progress empty, `chapter_count` kept.

## Checks to run
The tests of `fiction`, `vault`, `portability`, `shared`; in `backend/apps/sync/tests`: `test_round_trip`, `test_apply`, `test_resolve`, `test_pick_fields`, `test_comparison`, `test_take_back`, `test_old_versions`, `test_delete_list`; `assistant/tests/test_entry_chunks.py`; `backend/tests/test_*.py`; the canary scan with `-k "fiction or chapter or search or export"`; the light `check.py` steps.

## Done when
Every rule, text and walk-through named above has a passing test and no privacy, sync or deletion rule lost one. No existing migration is changed. A behaviour the spec leaves open: stop and report.
