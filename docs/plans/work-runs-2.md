# Plan 2 of 2: reading and watching runs in admin, export, import and the assistant

**Goal**: the owner adds, reads, fixes and deletes runs on the story and film pages, exports them, brings old dates in from a file, and
the assistant reads them. Plan 1 is on `main` (`WorkRun`, `check_run`, `check_open_run`, `add_run`, `list_runs`, `in_run_order`, `shared.partial_date`).
Spec, read first: `docs/modules/vault.md` → Reading and watching runs; `docs/modules/portability.md` → Columns and Texts (the rows on runs).
No migration, no dependency, no change to sync or privacy rules.

## Code
- `vault/selectors/works.py`
  - `run_text(number, run, *, labels, note_max=None) -> str`: the spec's line (dates, result from `labels`, note, "…" when cut).
  - `runs_by_entry(entries, *, mode) -> dict[UUID, list[WorkRun]]`: one query, `visible_children`, each list in order (as `other_names_by_entry`).
  - `run_lines(runs) -> list[tuple[str, str]]`: ("Lần đọc/xem {n}", rest of the line, whole note), generic labels. `fiction/chunk_sources.py` and
    `film/chunk_sources.py` add it after `work_lines`, from `vault.list_runs(entry_id, mode=PrivacyMode.PUBLIC)` (the assistant asks only for live entries that are not NSFW).
  - `run_text` and `run_lines` are pure: listed beside `work_lines` in `backend/tests/test_architecture.py`.
- `vault/admin_runs.py` (new; `admin_kit.py` is long enough)
  - `RunFormMixin`: fields `new_run_status`, `new_run_started`, `new_run_ended`, `new_run_note` (text area), labels and help as in the spec, `autocomplete="off"`;
    the module gives its three status labels. `new_run() -> RunData | None`: None when nothing is filled. `clean`: the service's checks as
    form errors beside the field they concern; something typed without a result → the message on the result field; on a change page also `check_open_run`.
  - `RunsAdminMixin`: put before `EntryAdminMixin`. Read-only line list (label from the module), a last fieldset for the new run, on add and change
    pages, **after** the fieldset that gets the NSFW box; `save_new_run(request, obj, form)`, which `FictionAdmin.save_model`
    and `FilmAdmin.save_model` call last, after `obj.pk = saved.pk` (both write their own `save_model` without `super()`).
  - `WorkRunAdmin` (registered in `vault/admin.py`; as `people/admin/decisions.py`): `StaleFormMixin` with the entry's token, list with entry name, result, dates
    as the owner reads them, filter by result; no add. The form sends the shown dates in the owner's form (`05/2019`) and checks all four fields together, so an open
    run whose end is still filled is refused, never emptied silently. `clean` puts the stored form of the dates (from `check_run`) into
    `cleaned_data`, else the model's own validator refuses `05/2019`. After save (not "Lưu và tiếp tục sửa") or delete: back to the work's change page.
  - Every read with `request_mode(request)`; every write through the services.
- `fiction/admin.py`, `film/admin.py`: use both mixins ("Các lần đọc" / "Các lần xem", "Thêm một lần đọc" / "Thêm một lần xem", `STATUS_LABELS`).
  Add the two mixin names to `ALLOWED_NAMES` in `backend/tests/test_architecture.py`.
- `fiction/exports.py`, `film/exports.py`: the column after "Tiến độ", from `runs_by_entry` and `run_text`, joined by "; ".
- `portability/work_columns.py`: the module gives its heading ("Lần đọc" / "Lần xem"); `WorkValues.runs: tuple[RunData, ...]`, each `done`; parse and errors as in the
  spec, `check_run` for the date rules (`vault.clock` for today); `write_work_extras` adds them. "Cách ghi": "Các lần đã đọc, cách nhau bằng ;, mỗi lần ghi ngày kết
  thúc hoặc bắt đầu → kết thúc" ("đã xem"), example `2019; 03/2024 → 05/2024`. `fiction/imports.py`, `film/imports.py`: the column after "Tiến độ".

## Tests first
- `vault/tests/test_run_text.py`: every date shape of the spec; the cut note; labels of each module.
- `fiction/tests/test_fiction_admin.py`, `film/tests/test_film_admin.py` (walk-throughs 1 to 5): add on the change page and with a new work in one save; nothing filled = no
  run; each message, with what was typed kept and nothing saved, the other changes of the page included; the lines link to the run's page; an NSFW work with its box still in the first fieldset; markup in a note is escaped.
- `vault/tests/test_runs_admin.py`: a run with `05/2019` whose note alone is changed saves; fix and delete lead back to the work; "Lưu và tiếp tục sửa" stays; open with an end refused; a second open one refused; a stale
  page refused; bulk delete through the service (outbox rows); no add page; without the PIN an NSFW work's run is not listed and its page answers like a missing one.
- Export: the column for none, one, several, a note with `|` and a line break; an NSFW work's runs never in a normal file (extend the existing test).
- Import: `2019; 03/2024 → 05/2024`, `->`, one side empty, a JSON list, a Markdown frontmatter value; each error text; the written runs are `done`; the template and
  the page's column table have it; a preview counts as unchanged when nothing changed.
- Assistant: a story's text holds its runs, updated after a run is added and removed; an NSFW story has none.
- Canary: `test_admin_canary.py` covers the new page (`WorkRun` in the set the PIN shows).

## Checks to run
`uv run pytest backend/apps/vault backend/apps/fiction backend/apps/film backend/apps/portability backend/apps/assistant backend/tests/test_architecture.py backend/tests/test_owner_text.py`,
`uv run pytest -n auto backend/tests/canary`, then `uv run python scripts/check.py --fast`.

## Done when
Every walk-through, message and rule of the spec section has a passing test and no existing test is weakened. A behaviour the spec leaves open: stop and report.
