# Plan 7.4 — Places (`location`)

Spec: [modules/location.md](../modules/location.md). Every rule, label, text and
walk-through is there; copy the texts exactly. Recipe:
[adding-a-module.md](../adding-a-module.md); templates: `apps/knowledge` (an entry
module with the admin kit), `apps/fiction` (country picker, `work_data`), `vault`
`reference_loader.py` + `0011_load_reference_data` (a loader a data migration calls),
`scripts/gen_reference_data.py` (a hand-run generator that keeps ids).

## Goal
The owner adds, edits, filters and finds places in admin (type, status, street, ward and
province picked from the official list, country, coordinates with a map link, rating,
review, tags, photos on the page); the API lists, adds and changes them and lists the
provinces and their wards; export `places.md`; PUBLIC mode never sees a hidden place.

## Approved ask-first items (owner, 2026-12-14)
- App label `location` (permanent, ADR-0001; listed in the brief).
- One-off tool `xlrd==2.0.2` for the generator only (`uv run --no-project --with
  xlrd==2.0.2`), not an app dependency; download of the two Excel exports from
  `danhmuchanhchinh.nso.gov.vn` by the generator's `fetch`.
- Data migration `location/0002` loading `admin_units.json` (insert and update, never
  delete; reverse is a no-op), and one such migration per later update of the file.
- Nothing else. If the work seems to need more (a dependency, a sync format change,
  another data migration), stop and report.

## Settled with this plan
- **Generator** `scripts/gen_admin_units.py` (subcommands with `argparse`):
  - `fetch <dir>` (urllib, one cookie jar, a full desktop Chrome User-Agent; verified by
    hand 2026-12-14): GET `https://danhmuchanhchinh.nso.gov.vn/default.aspx`; collect
    every `<input>` name/value of the form (skip button types and unchecked boxes); add
    the empty `<name>$CVS` fields the browser sends for `cmbCap`, `cmbCap$DDD$L`,
    `txtNgay`, `txtNgay$DDD$C`, `txtMa`, `txtTen`, `check`, `check2`, `chkDienTich`,
    `chkDanSo`, `chkGhiChu`, `rNgayBoQH`, `rNgayBoQH$DDD$C`, `txtBoQH` (each prefixed
    `ctl00$PlaceHolderMain$`); set the level: `ctl00_PlaceHolderMain_cmbCap_VI` and
    `ctl00$PlaceHolderMain$cmbCap$DDD$L` = `1` (provinces) or `3` (wards),
    `ctl00$PlaceHolderMain$cmbCap` = `Tỉnh` or `Xã`. Wards only: first POST the grid
    callback (`__EVENTTARGET`/`__EVENTARGUMENT` empty, `__CALLBACKID` =
    `ctl00$PlaceHolderMain$grid3`, `__CALLBACKPARAM` = `GB|19;14|CUSTOMCALLBACK0|;`).
    Then POST with `__EVENTTARGET` = `ctl00$PlaceHolderMain$btnExcel`,
    `__EVENTARGUMENT` = `Click`; the answer must be `application/xls` (else stop with
    its status); save `provinces.xls` and `wards.xls` in `<dir>` (outside the repo).
  - `build <provinces.xls> <wards.xls>`: headers must be exactly `Mã, Tên, Tên Tiếng
    Anh, Cấp, Nghị định` and that plus `Mã TP, Tỉnh / Thành Phố` (else stop); skip rows
    with an empty code (the "Số lượng" footer); clean names (NFC, blank runs collapsed,
    first letter upper case); check codes (2 and 5 digits, unique), every ward's province
    code known and its province name equal to the province row's (else stop). Merge into
    `backend/apps/location/admin_units.json` as the spec's Official list (known code
    keeps its id, new code `uuid.uuid7()`, missing code `closed: true`). File:
    `{"source", "as_of", "provinces": [{id, code, name, closed}], "wards": [{id, code,
    name, province (code), closed}]}`, rows by code, UTF-8, `ensure_ascii=False`,
    `indent=1`. Prints counts (open, closed, new, renamed).
  - Run `fetch` then `build` once; commit the JSON (34 + 3 321 rows expected).
- **App** `apps/location`: `apps.py` (verbose "Địa điểm"; registers the kind
  `public_by_default=True`, search source, exporter), `models.py`, `admin_units.py`
  (pure loader: `read_units()`, `apply_units(province_model, ward_model, units)` taking
  models so the migration passes `apps.get_model` ones; computes `short_name` by
  removing the spec's prefixes, `normalized` with `shared.text.normalize_name`,
  `position` by `vietnamese_sort_key(short_name), name, code`), `services.py`,
  `selectors.py`, `schemas.py`, `api.py`, `admin.py`, `search_sources.py`, `exports.py`,
  migrations `0001` (tables) and `0002` (data), `tests/`.
- **Models** as the spec table; constraints `location_place_coordinates` (both or
  neither, ranges) and `location_place_ward_needs_province`, messages as module
  constants shared with the services; `Place.ward` `limit_choices_to={"closed": False}`,
  `related_name="+"`; `Place.entry_ptr` as `Note`'s.
- **Services**: exceptions (`VaultError`, spec texts, each with `field`):
  `StreetTooLong`, `ReviewTooLong`, `InvalidCoordinates`, `WardNotInProvince` (text built
  from the ward's province name), `VietnamOnly`, `UnitClosed`, `InvalidPlace`;
  `ProvinceNotFound`/`WardNotFound(NotFoundError)`. `clean_place_fields` returns the
  values to store; Việt Nam is the country with code `VN` from
  `vault.selectors.list_reference`. `parse_coordinates` uses `Decimal` and
  `ROUND_HALF_UP` on a regex `^\s*(-?\d+(?:\.\d+)?)\s*[,\s]\s*(-?\d+(?:\.\d+)?)\s*$`.
- **Selectors**: as the spec; `address_text` used by admin, export and search.
- **API**: routers `/places` and `/provinces` in `config/api.py`; schemas as the spec
  (decimals as `str`, `ward`/`province` `{id, name, closed}`); `PlacePatch`
  `extra="forbid"`.
- **Admin**: `PlaceForm(TaggedEntryForm)` (title label "Tên"; `coordinates` and
  `rating` form fields; country initial Việt Nam on add; ward and province querysets =
  open rows plus the place's current one; `clean()` calls `clean_place_fields` and adds
  each error to its field); `PlaceAdmin(EntryAdminMixin, …)` with `autocomplete_fields
  = ("ward",)`, read-only `map_link` and `photos` on edit (`media.selectors.list_media`,
  `<img src="{api:media_small}" width="80" alt="">` or `media.services.picture_problem`,
  "Thêm ảnh" → `reverse("admin:media_media_add") + "?entry=<id>"`), columns and
  filters (`ProvinceFilter`, `CountryFilter` over `place_provinces`/`place_countries`).
  `ProvinceAdmin`, `WardAdmin`: view only, `search_fields = ("normalized",)` with
  `get_search_results` → `search_wards`, `ordering = ("position",)`.
- **Elsewhere**: `vault/admin_kit.py` `save_entry_extras` + rating; `media/admin.py`
  `add_view` takes `?entry=<uuid>` as the initial Mục (ignored when not a UUID);
  `pyproject.toml` import-linter `containers` + `apps.location` and layer
  `(admin_units)` beside `(reference_loader)`; `config/settings/base.py`;
  `backend/tests/test_outbox_complete.py` (`location.place`: ENTRY; `location.province`,
  `location.ward`: NOT_SYNCED "official list shipped with the code; a data migration
  loads it on each machine"; `load_admin_units`, `parse_coordinates`,
  `clean_place_fields` in `NOT_WRITES`); `test_migrations.py`; `test_api.py` OpenAPI;
  canary fixtures and probes.

## Tests first (one line per rule)
- Generator: the merge is `merge_units(old, province_rows, ward_rows)` over plain lists
  (xlrd only reads the files), tested without xlrd: cleaning, kept id, new id, closed,
  renamed; a bad header, an unknown province code or a province name mismatch stops.
- Loader: inserts all, second run changes nothing, updates a renamed row, marks closed,
  never deletes, `position` order (An Giang first; "Đ" after "D"), `normalized`.
- `parse_coordinates`: `10.7723,106.698`, spaces only, minus, 7 decimals rounded,
  empty → None; commas as decimal marks, one number, letters, 90.000001, -180.1 refused.
- `clean_place_fields`: street and review cleaning and limits; ward sets province;
  mismatch; foreign country with ward or province; no country → Việt Nam; closed unit
  refused, kept when unchanged; unknown id → not found.
- Create/update: own keys only, no-change no write (same `rev`), PUBLIC refusals,
  hidden/trashed/missing → 404, rating via `set_rating`.
- `address_text`: all parts, missing parts, foreign, closed suffix.
- Visibility: hypothesis property over `list_places` (PUBLIC equals all minus hidden);
  `place_provinces`/`place_countries` omit values used only by hidden places.
- `search_wards`: `bến thành`, `BẾN THÀNH`, `đà lạt` finds "Phường Xuân Hương - Đà
  Lạt"; closed absent from the autocomplete view; `position` order.
- Search by street, ward and review; dedup kind `location.place`; export columns.
- HTTP: every route both modes, 404 for hidden equals a random id's; `/provinces` and
  its wards answer the same in both modes, open rows only, unknown id → 404; OpenAPI.
- Admin: walk-throughs 1–6, 8–9 (columns, address, defaults, messages under the right
  field, map link URL and attributes, photo section and "Chưa có ảnh.", Thêm ảnh
  preset, a place on a closed ward re-saves); unit pages view only, in `position`
  order, searchable, wards filter by province; kit Điểm saves; media add preset.
- Canary with the spec's fixtures; owner-text checks; `SYNC_TABLE`.

## Risks
- The JSON is ~400 KB (estimate); load it once per migration run, in one transaction
  with `bulk_create`/`bulk_update`.
- Django's autocomplete needs `has_view_permission` on `WardAdmin`; the PIN redirect
  still guards `/admin/autocomplete/`.

## What the owner can use
Địa điểm in admin: places with a picked ward/province, coordinates and map link, rating,
review, tags and photos; read-only lists of provinces and wards.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md`, `docs/data-model.md`,
`docs/architecture.md` (location → media) and the diagrams when closing.

## Review
Round 1 (Claude, 2026-12-14), on `76ead3d`. Gate, code and privacy reviews: no blocker.

1. **Important — changing the ward is refused when the province box keeps the old
   province** (`backend/apps/location/services.py:139-144`; test
   `backend/apps/location/tests/test_places.py:96-97` locks the old behaviour in).
   Scenario: Phở Gió is on Phường Bến Thành (Thành phố Hồ Chí Minh). The owner picks a
   ward in Tỉnh Lâm Đồng in admin (the form still posts Tỉnh/thành = Hồ Chí Minh), or
   sends `PATCH {"ward": <Lâm Đồng ward>}` → "Phường/xã này thuộc Tỉnh Lâm Đồng, không
   thuộc…". Same after a list update closes a province (walk-through 9 promises "picking
   a current ward replaces it"; today it fails). The spec rule is now precise
   (`docs/modules/location.md` → Rules → Ward and province): a province left as it was
   (empty, not sent, or equal to `current.province_id`) becomes the ward's; only a
   province chosen in this edit that differs from the ward's raises `WardNotInProvince`.
   Fix in `_address_fields`: raise only when `province_id` is not None and differs from
   `current.province_id` (or `current` is None) and from `ward.province_id`; otherwise
   take `ward.province`. Tests: update replaces the ward with one in another province
   (PATCH with ward only, and the admin form posting the old province); a place on a
   closed ward and closed province moves to an open ward elsewhere; walk-through 3
   (new place, or a changed province, that mismatches) still gives the message.

Nits (fix while there):
- `services.py:62`: `WardNotInProvince.public_message` at class level is the
  constraint text; make it a fixed generic mismatch sentence.
- `backend/tests/test_architecture.py:29`: the comment says the country selector
  annotates rows; it only types them. Correct the comment.
- `pyproject.toml:115`: add `(displays)` as a layer just above `(adapters)`, so it
  cannot import selectors or services later.
- The `:.6f` format lives in `displays.py:17`, `schemas.py:75,79` and `admin.py:265`;
  one per-number helper in `displays.py`.
- `services.py:229`: `update_place` returns the in-memory place; return
  `selectors.get_place(entry_id, mode=mode)` like `create_place`.
- Canary: give the PRIVATE place fixtures their own coordinates (not the public
  `10.772300, 106.698000`), and add one `/api/search/module` probe for `xuân hương`
  (module `location`), the ward only a hidden place uses.
