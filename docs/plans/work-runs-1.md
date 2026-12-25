# Plan 1 of 2: reading and watching runs, the core (`vault`)

**Goal**: a story or film keeps every reading or watching with its own dates, result and note, through services and API.
Spec, read first: `docs/modules/vault.md` → Reading and watching runs (its Rules, Data and message table decide). Plan 2 does
the admin, export, import and the assistant: leave them out, `sync` apart from the one display line below.
**Approved** (owner, 2026-12-25): the new table with its migration, its rows in the sync bundles. No new dependency, no privacy change.

## Code
- `backend/shared/partial_date.py` (pure helpers and one field; `shared/sealing.py` shows that Django is allowed there)
  - `parse(text) -> str`: "" for blank; `12/05/2019`, `5/2019`, `2019` (day first) and ISO `2019-05-12`, `2019-05`, `2019`
    → ISO cut short, zero-padded. Real calendar dates only, year ≥ 1900, ASCII digits only; else `ValueError`.
  - `show(value) -> str`: `12/05/2019`, `05/2019`, `2019`. `first_day(value)`, `last_day(value) -> date`.
  - `PartialDateField(models.CharField)`: `max_length=10`, `blank=True`, `default=""` set by the field; a validator
    refuses text that is not already in the stored form (a received bundle goes through it in `clean_fields`), with the date message.
- `vault/models.py`: `RunStatus` (values of `ProgressStatus.IN_PROGRESS/DONE/DROPPED`, same generic labels), `WorkRun` as in the
  spec, `related_name="runs"`, `__str__` = id, verbose name and plural "lần đọc/xem", labels and help texts from the spec, note
  help "Ví dụ: Đọc bản dịch cũ.". Constraints `vault_workrun_one_open` (unique `entry` where in progress) and
  `vault_workrun_open_has_no_end`, with the spec's messages, one constant shared with the service. `Meta.ordering =
  ["started_on", "ended_on", "id"]`: only for the conflict and old version pages (`sync.comparison.in_own_order`), by date there instead of by text; readers use `in_run_order`. Migration `0023_work_runs.py`: only `CreateModel` and constraints.
- `vault/selectors/works.py` (it grows; keep `work_lines` as it is)
  - `in_run_order(runs) -> list[WorkRun]`: the spec's Order; key `(in progress, started_on or ended_on, id)` ("" sorts first).
  - `list_runs(entry_id, *, mode)`: `get_entry` first, so hidden is 404, then `visible_children`. `get_run(run_id, *, mode)`, `RunNotFound(NotFoundError)`.
- `vault/services/runs.py`
  - `RunData(status, started_on="", ended_on="", note="")`, frozen; dates as typed, `None` = "".
  - Errors, each with its spec message: `InvalidRun` (base; unknown status, wrong type, unknown key: "Chọn kết quả cho lần đọc/xem này."), `InvalidRunDate`,
    `RunDatesReversed`, `OpenRunHasEnd`, `SecondOpenRun`, `NotAWork`.
  - `check_run(run, *, now) -> RunData`: parses and checks one run (dates not after today by `first_day`, start and end by
    `first_day(start) > last_day(end)`), note NFC and trimmed. Forms and the import will call it too.
  - `check_open_run(entry_id, *, mode, exclude=None)`: raises `SecondOpenRun`.
  - `add_run`, `update_run`, `remove_run` as in the spec; `transaction.atomic`, `save_with_stamp(entry, now=now, fields=[])`
    after the row, nothing written when nothing changes. `update_run` checks the whole result, not only the keys sent;
    a change to `in_progress` without an `ended_on` key empties the end.
  - A work is an entry whose model (`django_apps.get_model(entry.kind)`) is a subclass of `Work`; any other visible entry → `NotAWork`; an unknown kind too.
- Export the new names in `vault/selectors/__init__.py` and `vault/services/__init__.py`.
- `vault/schemas.py`: `RunIn` and `RunPatch` (`extra="forbid"`; dates and note `str | None`; PATCH passes `payload.dict(exclude_unset=True)`, as `film/api.py`), `RunOut` (`id`, `status`, `started_on`,
  `ended_on`, `note`). `vault/api.py`: the four routes, `runs_router`, mounted at `/runs` in `config/api.py`; handlers as for names.
- Search: `vault/internal.py` → `run_notes_of(entry_id) -> list[str]` (as `names_of`, the empty ones left out), added to every entry's
  document in `vault/indexing.py`. The modules' search sources do not change.
- `sync/comparison.py` → `_text`: a `PartialDateField` value goes through `show`; one it cannot read is shown as it came.

## Tests first
- `shared/tests/test_partial_date.py`: every accepted form; refused: `31/02/2019`, `13/2019`, `2019-5-1x`, `1899`, `20190`, `５/2019`; show; first
  and last day (February of a leap year); the validator refuses `05/2019` as stored text. Hypothesis: `parse(show(x)) == x` for any day, month or year.
- `vault/tests/test_runs.py` (services, a story and a film): add with only a status; year, month and day dates stored short; today and this year
  accepted, tomorrow, next month and next year refused (Vietnam time, near midnight UTC); `05/2019` → `2019` accepted, `2021` → `2020` refused; in
  progress with an end refused; back to in progress without the key empties the end, with an end refused; a second open run refused on add and on
  update, allowed after the first closes; changing the open run itself is fine; the order with undated, end only, open; a note is NFC and
  trimmed; status, progress, rating and episodes of the work untouched, and a run untouched when those change; same values again: no new `rev`, no outbox row; each write: one new
  `rev`; a note, a wallet → `NotAWork`; hidden, trashed → not found for all of add, list, get, update, remove; the database refuses two open runs and an open one with an end.
- `vault/tests/test_runs_api.py`: each route once with success and its 400, 404, 422 (a number as a date, an unknown key); PATCH of the note alone keeps the dates, `null` empties one; PUBLIC on an NSFW work 404.
- Search: a word of a note finds the story and the film, not after the run is removed; PUBLIC does not find an NSFW one by it.
- Sync (`sync/tests/test_round_trip.py`, `test_pick_fields.py`, `test_take_back.py`, their helpers): runs arrive as they are, removed ones go; a bundle with
  `started_on: "05/2019"` is refused; two machines that each added a run: a conflict with one choice for the list, dates shown `05/2019`; an old version's runs taken back.
- Project-wide: `test_outbox_complete.py` (`"vault.workrun": ("child", "entry_id")`, the three services, the two checks in `NOT_WRITES`), `test_architecture.py` (`in_run_order` is a pure function: its list beside `work_lines`), `sync/tests/laptop.py` → `populate` gets a run, `test_owner_text.py`,
  canary `factory.py` (a run on every story and film, the canary in its note only on the NSFW ones, its id in `private_ids` or `public_ids` like the episodes), `probes.py` (four probes, route targets), `test_admin_canary.py` only if it asks.

## Checks to run
`uv run pytest backend/shared backend/apps/vault backend/apps/fiction backend/apps/film backend/tests/test_outbox_complete.py backend/tests/test_architecture.py backend/tests/test_owner_text.py`,
the sync files touched, `uv run pytest -n auto backend/tests/canary`, then `uv run python scripts/check.py --fast`.

## Done when
Every rule of the spec section outside Admin, Export, Import and Assistant has a passing test and no existing test is weakened. A behaviour
the spec leaves open: stop and report.
