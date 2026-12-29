# Plan: import places from a file

**Goal**: "Xuất / nhập dữ liệu" → Địa điểm → "Nhập từ file" takes many places at once, with address, coordinates and price; the export has the same columns.
Spec, read first: `docs/modules/small-gaps.md` → How the owner uses it (3), 1. Places → Import and export, Texts (the three "Row:" lines); `docs/modules/portability.md` → the CSV/JSON import and the `.md` import. No model, no migration, no dependency. After `gaps-3-price.md` and `gaps-4-nearby.md`, whose rules it reuses.

## Code
- New `backend/apps/location/imports.py`, shaped as `apps/knowledge/imports.py`: `check`, `write`, `IMPORTER` (module `places`, title "Địa điểm", noun "địa điểm", long text "Nhận xét", `after_text`), registered in `location/apps.py`. The page, the template file and the link come from the registry; nothing is added to `portability` for them.
  Columns in the order of the spec's table; the example row is a whole, valid, made-up place; the "how" texts say the forms allowed in one short line.
- `check`, one row error per wrong column, all of them at once:
  - The shared cells by `check_entry_cells`; Điểm 1–10; Loại and Trạng thái by `read_label`; Quốc gia and Tiền tệ by the lookup of `work_columns._ref`, moved to `entry_columns` as `read_reference` (third user) and used by all.
  - Số nhà, Tọa độ, Giá with Tiền tệ, Ghé gần nhất, Nhận xét: `clean_place_fields` with only that column's fields, its error's `public_message` after "{Cột}: ". No rule is written a second time. Tiền tệ without Giá: nothing is kept, no error.
  - Phường/xã and Tỉnh/thành: new selectors `find_wards(text, *, province_id=None)` and `find_province(text)`, open units only, compared by `normalize_name`. The prefix may be left out; a prefix that is typed must be right ("Xã Ba Đình" is not "Phường Ba Đình"). "TP" and "TP." count as "Thành phố". The database does the ward search, one small query a row, never the 3 321 rows in Python.
    None → "Row: ward unknown"; several → "Row: ward in several provinces" with the provinces' names in their order, at most 5 and then "…"; a province that is wrong → its own error only, not one for the ward too. A ward alone brings its province. A ward not in the province that is given → "Row: ward unknown".
  - Then the address as one group through `clean_place_fields` (another country than Việt Nam with a ward or province → `VietnamOnly` at the column of its field).
  - `references` of the checked row: the tags, ward, province, country and currency found, so that a change after the preview is noticed.
- `write`: `create_place` with the checked fields, `write_entry_extras`, the rating. A date marks the place as visited (`clean_place_fields`); a row that says "Muốn đến" and has a date is set back with `update_place`, as the spec says.
- `location/exports.py`: "Địa chỉ" becomes "Số nhà, đường", "Phường/xã", "Tỉnh/thành" (a merged unit keeps its mark, as now); "Giá" (the text of the box, which the import reads) and "Tiền tệ" (the code) after "Tọa độ". No extra query per place.

## Tests first (`location/tests/test_imports.py`, `test_exports.py` where the export's tests are now)
- A full row (each column) from CSV, JSON and `.md` gives the place with every field; a row with only Tên; the template file imports without an error and gives its example.
- Units: with and without prefix, other case and spaces, NFD text; a ward name in two provinces, alone and with each province; a wrong prefix; a wrong province; a closed unit is not found; "TP. Hồ Chí Minh"; the official list itself: inside one province every short name finds exactly one ward (all 3 321, one test).
- Status: a date alone → Đã đến; "Muốn đến" and a date stay both; no date and no status → empty.
- Each wrong cell has its message at its column, and three wrong cells in one row give three errors; a long map link in Tọa độ; a 100 000-character cell in each text column answers at once.
- Giá `50k-80k` without Tiền tệ → VND; `4.50` with USD; `4.50` without → the price error; Tiền tệ alone.
- A place of the same name is "Đã có" and not ticked; the same name twice in one file is an error, as for stories.
- A tag, or the currency, deleted between preview and write → "Dữ liệu đã đổi", nothing written; one failing row writes none.
- Round trip (property): made-up places exported, their cells put in a CSV of the import's columns, imported into an empty database → the same fields.
- 1 000 rows with wards: a fixed small number of queries per row (`django_assert_max_num_queries` on 20 rows).
- Privacy: the import page and the export hold no NSFW name; a place's name equal to a hidden story's says nothing (dedup looks among places only). The canary's import probe covers the new module by the registry; check that it does.
- `test_export_api.py`, `test_outbox_complete.py`, `test_owner_text.py`, the docs test of modules if there is one.

## Checks to run
`backend/apps/location/tests`, `backend/apps/portability/tests`, `backend/apps/{fiction,film,knowledge}/tests` for imports, `backend/tests/test_architecture.py`, `test_owner_text.py`, `test_outbox_complete.py`; the canary scan with `-k "import or export or place"`; the light `check.py` steps.

## Done when
A CSV of made-up places with address, price and a date is previewed, written and seen in the list; the export shows the same. A behaviour the spec leaves open: stop and report.
