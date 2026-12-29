# Location (`location`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 7 slice 4
([roadmap.md](../roadmap.md) → Phase 7). Built on the vault core (names, tags, rating,
favourite, trash, search, dedup, reference countries: [vault.md](vault.md)), the admin
kit of notes ([vault.md](vault.md) → Phase 7) and images ([media.md](media.md)).

## Purpose
The owner's places (Địa điểm): restaurants and cafés they liked, spots they want to
visit, hotels, viewpoints. Each place has a name, a type, a status (want to go / been
there), an address picked from the official list of wards and provinces, a country, map
coordinates, a rating, the owner's review and photos (brief §6.2). The owner adds a place
after a visit or when a friend recommends one, and finds it again by name, by a word of
its address, by its province or by its type. Suggestions in plain words ("một quán cà
phê yên tĩnh ở Đà Lạt") come with RAG (Phase 8).

## NSFW
Never: places always show. Rules: [privacy.md](../privacy.md).

## How the owner uses it (admin)
Places and streets are made up; ward and province names come from the official list.
1. **Thêm quán đã đến.** Địa điểm → Thêm. Tên `Phở Gió`; Loại `Quán ăn`; Trạng thái
   `Đã đến`; Số nhà, đường `12 Hoa Sữa`; Phường/xã: types `bến thành` and picks "Phường
   Bến Thành — Thành phố Hồ Chí Minh"; Tỉnh/thành left empty; Quốc gia `Việt Nam`
   (already chosen); Tọa độ `10.772300, 106.698000` (copied from Google Maps); Điểm `8`;
   Nhận xét `Nước dùng trong, nên gọi tái nạm.`; Lưu → the list shows it on top: Tên
   "Phở Gió", Loại "Quán ăn", Trạng thái "Đã đến", Địa chỉ "12 Hoa Sữa, Phường Bến
   Thành, Thành phố Hồ Chí Minh", Điểm 8, ★ empty, Cập nhật "14/12/2026 16:20". Opening
   it shows Tỉnh/thành "Thành phố Hồ Chí Minh", filled from the ward.
2. **Lưu chỗ muốn đến.** Tên `Hồ Tuyền Lâm`, Loại `Thiên nhiên`, Trạng thái `Muốn đến`,
   Tỉnh/thành `Tỉnh Lâm Đồng`, nothing else. The filters "trạng thái: Muốn đến" and
   "tỉnh/thành: Tỉnh Lâm Đồng" list it. After the trip the owner sets `Đã đến`, Điểm `9`.
3. **Địa chỉ không khớp.** Phường/xã "Phường Bến Thành — Thành phố Hồ Chí Minh" with
   Tỉnh/thành `Tỉnh Lâm Đồng` → under Phường/xã: "Phường/xã này thuộc Thành phố Hồ Chí
   Minh, không thuộc tỉnh/thành đã chọn. Để trống ô Tỉnh/thành thì app tự điền." A
   province or ward with Quốc gia `Nhật Bản` → "Phường/xã và tỉnh/thành chỉ dùng cho địa
   điểm ở Việt Nam. Ở nước khác, ghi cả địa chỉ vào ô Số nhà, đường." Nothing is saved.
4. **Tọa độ không đúng.** Typing `10,7723 106,698` (commas as decimal marks) or
   `200, 106.7` shows under Tọa độ the message in Rules → Coordinates; nothing is saved.
   Emptying the box removes the coordinates.
5. **Mở bản đồ.** On a place with coordinates, the link "Mở trên Google Maps" under Tọa
   độ opens Google Maps at that point in a new tab.
6. **Ảnh của địa điểm.** The place's edit page has a section "Ảnh" with its small
   pictures, the main one first, and the link "Thêm ảnh" that opens Ảnh → Thêm with Mục
   already set to "Phở Gió (Địa điểm)". No photo yet: "Chưa có ảnh."
7. **Tìm lại, trùng tên.** The vault search with `bến thành` (module Địa
   điểm) finds Phở Gió by its ward, `hoa sữa` by its street, `tái nạm` by its review.
   Adding a second place named `phở gió` (another branch): the dedup check answers "đã
   có"; saving still works.
8. **Nước ngoài.** Tên `Ichiran Shibuya`, Quốc gia `Nhật Bản`, Số nhà, đường `1-22-7
   Jinnan, Shibuya, Tokyo`; Phường/xã and Tỉnh/thành empty. Địa chỉ in the list: "1-22-7
   Jinnan, Shibuya, Tokyo".
9. **Ghé lại.** On "Phở Gió": Ghé gần nhất `20/12/2026`, Lưu. The next time the owner is there, they type the new
   date over it. The app keeps only the latest one. On "Hồ Tuyền Lâm" (Muốn đến) typing `2026` also sets Đã đến.
10. **Phường đã sáp nhập.** After a later update of the official list (Official list
   below) merges a ward away, Phở Gió still shows it, as "Phường Bến Thành (đã sáp
   nhập)"; the Phường/xã search no longer offers it; picking a current ward replaces it.

### Admin texts and layout
Vietnamese, one message per rule, the same text in the API.
- Section "Địa điểm" (app); models "địa điểm", "tỉnh/thành", "phường/xã" (singular and
  plural alike).
- Place form, in this order, on add and on edit:
  - **Tên** (kit title): help "Ví dụ: Phở Gió. Hai địa điểm trùng tên (như hai chi
    nhánh) vẫn lưu được."
  - **Loại** (empty allowed): help "Quán nước gồm cà phê, trà sữa, quán bar. Chi tiết
    hơn thì thêm tag."
  - **Trạng thái** (Muốn đến / Đã đến, empty allowed).
  - **Ghé gần nhất** (one text box): help "Ví dụ: 20/12/2026, 12/2026 hoặc 2026. Lần sau ghé lại thì sửa ngày ở đây.
    Điền ngày thì trạng thái tự thành Đã đến."
  - **Số nhà, đường**: help "Ví dụ: 12 Hoa Sữa. Ở nước ngoài thì ghi cả địa chỉ ở đây."
    Too long → "Số nhà, đường dài quá 200 ký tự."
  - **Phường/xã** (type to search): help "Gõ vài chữ của tên, ví dụ: bến thành. Theo
    danh sách từ 01/07/2025 (không còn quận/huyện). Chọn phường/xã thì tỉnh/thành tự
    điền."
  - **Tỉnh/thành** (a list of the 34): help "Ví dụ: Tỉnh Lâm Đồng. Dùng khi chưa biết
    phường/xã."
  - **Quốc gia** (reference countries, common ones first; Việt Nam chosen on add).
  - **Tọa độ** (one box): help "Vĩ độ, kinh độ. Ví dụ: 10.772300, 106.698000. Trên
    Google Maps, nhấp chuột phải vào điểm rồi nhấp dòng số đầu tiên để chép." On edit,
    the link of walk-through 5 under it when set.
  - **Điểm** (1–10, empty allowed): help "Chấm sau khi đã đến. Để trống nếu chưa."
  - **Nhận xét** (a large text box, 10 lines): help "Món nên gọi, giờ mở cửa, đi cùng
    ai… Để trống được." Too long → "Nhận xét dài quá 20 000 ký tự."
  - **Tag** and **Yêu thích** (kit).
  - Edit only: the "Ảnh" section of walk-through 6.
- Place list: Tên · Loại · Trạng thái · Ghé gần nhất ("—" when empty) · Địa chỉ (the joined address, first 60
  characters, "…" when cut; empty → "—") · Điểm ("—" when empty) · ★ · Cập nhật
  (dd/mm/yyyy HH:MM, Vietnam time). Filters: loại, trạng thái, tỉnh/thành and quốc gia
  (each offering only values of places this mode sees), tag (kit), yêu thích. Order:
  most recently updated first, then newest created. Empty: Django's "0 địa điểm" with
  the Thêm button.
- "Tỉnh/thành" and "Phường/xã" pages: read only (no add, edit or delete), for looking a
  name up. Columns Mã · Tên · (wards: Tỉnh/thành) · Đã sáp nhập; search by name; wards
  filter by tỉnh/thành. Order: the Vietnamese order of the name without its prefix
  ("Tỉnh ", "Thành phố ", "Phường ", "Xã ", "Đặc khu "), so An Giang comes first.
- Deleting a place moves it to the trash, as for every entry.

## Rules
- **Name**: the entry's primary name, required (vault name rules).
- **Last visit** (ghé gần nhất; owner, 2026-12-29: one date, overwritten, no history and no note of its own): a **partial date**, as exact
  as the owner remembers: `20/12/2026`, `12/2026` or `2026` (day first; ISO is accepted too), stored as ISO text cut short in one column
  (`2026-12`; a full date with an "only the year is right" flag would hold a made-up day) and read back as typed. A real date from 1900 to
  today (Vietnam time); a month or year counts when it has begun. Anything else: "Ngày ghi như 12/05/2019, 05/2019 hoặc 2019, từ năm 1900 đến hôm nay; để trống nếu không nhớ."
  - A new or changed date sets Đã đến, whatever status is sent with it. Emptying it changes no status; a later "Muốn đến" (to go again) keeps the date; Đã đến needs no date.
- **Street** (số nhà, đường): NFC, inner runs of blank space become one space, trimmed;
  may be empty; ≤ 200 characters.
- **Ward and province**: both optional. A ward sets the province: a province left as
  it was (empty, not sent, or the place's current one) becomes the ward's, so picking a
  ward in another province just moves the place there (walk-through 10; Claude,
  2026-12-14, review); only a province chosen in the same edit that differs from the
  ward's → the "không thuộc" message (walk-through 3). Either one with a country
  other than Việt Nam → the "chỉ dùng cho địa điểm ở Việt Nam" message; with no country,
  the country becomes Việt Nam. A merged ward or province (`closed`) cannot be newly
  chosen ("Phường/xã hoặc tỉnh/thành này đã sáp nhập; hãy chọn đơn vị mới.") but stays
  on a place that has it until changed. An unknown id → not found.
- **Address** (shown in the list and search; the export has its parts): the non-empty parts street, ward
  name, province name joined with ", " (walk-throughs 1, 8); a closed unit's name gets
  " (đã sáp nhập)".
- **Coordinates** (Claude, 2026-12-14): decimal degrees, latitude first, as Google Maps
  copies them. Accepted: two numbers with a dot as decimal mark and an optional leading
  minus, separated by a comma and/or spaces (`10.7723,106.698`, `10.7723 106.698`); more
  than 6 decimals are rounded half-up to 6 (about 10 cm). Latitude −90…90, longitude
  −180…180. Anything else → "Tọa độ là vĩ độ, kinh độ dạng số thập phân, ví dụ:
  10.772300, 106.698000." Both set or both empty (a database check). Shown back as
  `10.772300, 106.698000`. An empty box clears them. A long Google Maps link is taken too, and what is near a place: [small-gaps.md](small-gaps.md) → 1.
- **Map link**: `https://www.google.com/maps/search/?api=1&query=<lat>%2C<lng>`
  (Google Maps URLs, verified 2026-12-14: no key needed, `api=1` required), opened with
  `target="_blank" rel="noopener noreferrer"`. Only the coordinates go to Google, and only
  when the owner clicks (owner, 2026-12-14).
- **Review**: NFC, CRLF → LF, trimmed; ≤ 20 000 characters (keeps sync bundles and the
  search index small).
- **Rating**: the vault's 1–10 or empty (`RATING_MESSAGE`), through `set_rating`.
- **Duplicates**: dedup by name warns, never blocks (two branches share a name).

## Official list of wards and provinces (Claude, 2026-12-14)
- Source: the administrative units lookup of the General Statistics Office
  (`danhmuchanhchinh.nso.gov.vn`, Cục Thống kê), which keeps Decision 19/2025/QĐ-TTg
  (in force 01/07/2025: 34 provinces, 3 321 communes, codes never reused) up to date with
  later resolutions (three provinces became "Thành phố" in 2026). Checked 2026-12-14:
  34 provinces (9 centrally governed cities, 25 provinces) and 3 321 wards (709 phường,
  2 599 xã, 13 đặc khu), codes unique, every ward's province code known (verified).
- `scripts/gen_admin_units.py`, run by hand, never by the app, with xlrd as a one-off
  tool (`uv run --no-project --with xlrd==2.0.2`, like Babel): `fetch <dir>` saves the
  site's two Excel exports (province level, ward level, as of today); `build
  <provinces.xls> <wards.xls>` writes `backend/apps/location/admin_units.json`. The
  file only grows: a known code keeps its id and takes the new name; a new code gets a
  new UUIDv7; a code missing from the export stays with `closed: true`. Names are NFC
  with blank runs collapsed (40 names in the export hold line breaks or double spaces)
  and a capital first letter (one ward starts with "xã").
- Loading: `admin_units.apply_units(province_model, ward_model, units)` makes the
  tables equal the file (insert missing codes, update name, short name, province and
  `closed`; never delete; one transaction). `services.load_admin_units()` calls it with
  the live models, data migration `0002` with `apps.get_model` ones (as vault's
  reference loader; a later column must stay optional there, or 0002 breaks on a fresh
  install); **every later update of the file adds a new data migration that
  calls it again**. Sync reads a bundle only when this machine has applied all of the
  sender's migrations ([sync.md](sync.md) → bundle `schema`), so a place never arrives
  pointing at a ward this machine lacks: the other machine is told to update the app
  first.
- Not synced: both machines load the same file from the code; the owner cannot edit it.
- Updating (owner, 2026-12-14): when the owner hears of a change, Claude refetches,
  rebuilds and adds the migration (a short slice), and runs `rebuild_search_index`:
  a place's search document holds its ward and province names as of its last save
  (known limit until then: a renamed ward finds its places by the old name only).

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Province` (tỉnh/thành) | — | `id` (fixed from the file), `code` (2 digits, unique, "mã"), `name` ("tên", ≤ 100), `short_name` (≤ 100, name without "Tỉnh "/"Thành phố "), `position` (int, set by the loader), `closed` ("đã sáp nhập") | Not an entry, no sensitivity; ordered by `position`; `__str__` = name, plus " (đã sáp nhập)" when closed |
| `Ward` (phường/xã) | — | `id`, `code` (5 digits, unique), `name` ("Phường Bến Thành"), `short_name`, `normalized` (`shared.text.normalize_name` of the name, for search), `province` (FK `Province`, PROTECT), `position`, `closed` | Same; `__str__` = "Phường Bến Thành — Thành phố Hồ Chí Minh", plus " (đã sáp nhập)" when closed |
| `Place` (địa điểm) | `Entry` | `place_type` ("loại", `PlaceType`, "" = not set), `status` ("trạng thái", `PlaceStatus`, "" = not set), `last_visited_on` ("ghé gần nhất", partial date, ""), `street` ("số nhà, đường", ≤ 200), `ward` (FK `Ward`, null, PROTECT, "phường/xã"), `province` (FK `Province`, null, PROTECT, "tỉnh/thành"), `country` (FK `vault.Country`, null, PROTECT, "quốc gia"), `latitude`, `longitude` (decimal 9,6, null, "vĩ độ", "kinh độ"), `price_low`, `price_high` (minor units, null), `currency` (FK `vault.Currency`, null, PROTECT, "tiền tệ"), `review` ("nhận xét") | Checks: both coordinates or neither, each in range; no price, or the first and the currency; the second price above the first; a ward needs a province. `entry_ptr` with `related_name="+"` (as `Note`) |

- `PlaceType` (owner, 2026-12-14): `food` "Quán ăn", `drink` "Quán nước", `stay` "Chỗ
  ở", `sight` "Tham quan", `nature` "Thiên nhiên", `shopping` "Mua sắm", `fun` "Vui
  chơi", `other` "Khác". Stored codes never change; a label may. A new type: the owner
  asks, Claude adds it.
- `PlaceStatus` (owner, 2026-12-14): `want` "Muốn đến", `visited` "Đã đến".
- `position`: the rank in Vietnamese order (`shared.text.vietnamese_sort_key`) of the
  short name, then the name, then the code, recomputed by every load, so the database
  can sort as a Vietnamese reader expects (SQLite cannot).
- `Place.ward` has `limit_choices_to={"closed": False}`, so the admin's type-to-search
  offers open wards only; the place form adds the place's current ward to its choices,
  so a place on a merged ward still saves (walk-through 10).
- Coordinates are decimals, not floats, so `10.772300` comes back exactly; sync bundles
  carry decimals as text (verified: `sync/bundle.py`).

## Use cases (services)
- `create_place(*, mode, now, names, fields)`: `fields`
  holds the place's own fields, named as in the API (`place_type`, `status`, `last_visited_on`, `street`,
  `ward`, `province`, `country` as ids, `coordinates` as text, `review`); the Rules
  through one `clean_place_fields(fields, *, mode, now, current)`, which the admin form also
  calls (each error names its form field); country by `vault.selectors
  .get_reference`; through `vault.create_entry`, then `add_names`, as `create_note`.
- `update_place(entry_id, *, mode, now, changes)`: only those keys (another →
  `InvalidPlace`, "Không sửa được trường này của địa điểm."); hidden, trashed or missing
  → not found; the Rules on the merged result (changing only the ward re-checks the
  province); no real change → no write; through `vault.save_with_stamp`.
- `parse_coordinates(text) -> tuple[Decimal, Decimal] | None`: the Coordinates rule
  (`None` for an empty box); the admin form and the API share it.
- `load_admin_units()`: the Loading rule above.
- Kit (vault): `EntryAdminMixin.save_entry_extras` also saves a changed Điểm through
  `set_rating`, so other entry admins can show it later.

## Reads (selectors)
- `list_places(*, mode, place_type, status, province_id, country_id, tag_ids,
  favorite)`: most recently updated first, then newest created; through `entry_rows`.
- `get_place(entry_id, *, mode)`: hidden, trashed and missing look alike (404).
- `place_provinces(*, mode)`, `place_countries(*, mode)`: the provinces and countries
  of places this mode sees (admin filters); one used only by hidden places is absent.
- `list_provinces()`, `province_wards(province_id)`: open units by `position`;
  `search_wards(queryset, text)`: the rows whose `normalized` contains the normalised
  text, by `position` (the ward admin's search and the type-to-search, which pages by
  20 and adds the open-only limit).
- `address_text(place)`: the Address rule (list, search); it and the
  coordinate text live in `displays.py`, below selectors, so the search source
  shares them.
- Search: module `location`; the search source adds the address and the review. Dedup
  kind `location.place`.
- Photos: `media.selectors.list_media(entry_id, mode=…)` (location → media, one way).

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/places` | List (query `type`, `status`, `province`, `country`, `tags`, `favorite`), paged |
| POST | `/api/places` | Create `{names, place_type, status, last_visited_on, street, ward, province, country, coordinates, price, currency, review}`; refused under `/api/nsfw/` |
| GET | `/api/places/{id}` | Detail: entry fields, own fields, `ward` and `province` `{id, name, closed}` or null, `address`, `latitude`, `longitude` (decimal text or null), `price` (the text of the box, "" when none), `currency` (id or null) |
| PATCH | `/api/places/{id}` | Change own fields (`coordinates`, `last_visited_on`: text, or "" to clear); the date comes out as stored (`2026-12`) |
| GET | `/api/provinces` | The open provinces `{id, code, name}` (whole) |
| GET | `/api/provinces/{id}/wards` | Its open wards `{id, code, name}` (whole, ≤ 200) |

Photos stay on `/api/media?entry={id}`.

## Export
`places.md`, title "Địa điểm": Tên · Tên khác · Loại · Trạng thái · Ghé gần nhất (as typed) · Số nhà, đường ·
Phường/xã · Tỉnh/thành · Quốc gia · Tọa độ · Giá (as in the box) · Tiền tệ (code) · Điểm · Yêu thích · Tag · Cập nhật (dd/mm/yyyy) · Nhận xét (one line). Sorted
by name in Vietnamese order. The import reads the same columns: [small-gaps.md](small-gaps.md) → 1.

## Privacy notes
- Reads through `entry_rows` / `get_entry`; a place is never NSFW.
- The map link sends only coordinates, only on the owner's click, from the
  admin; `noreferrer` keeps the admin address from Google.
- Photos through the media selectors only.
- Canary: probes for every endpoint, writes
  included; export, module search and the filter choices.

## Tests (written first)
Rules (street cleaning and limit; ward sets province, mismatch, foreign country, no
country → Việt Nam, closed unit refused but kept; every accepted and refused coordinate
form, rounding, ranges, both-or-neither, clearing; review cleaning and limit); create
and update (own fields only, no-change no write, PUBLIC-mode refusals, hidden/trashed →
404); address text (all parts, missing parts, foreign, closed); order and filters with a
hypothesis property (PUBLIC list equals the list without hidden entries); filter choices
hide values used only by hidden places; ward search (case-insensitive, accents as typed, `đà
lạt` finds "Phường Xuân Hương - Đà Lạt", closed absent from the type-to-search, in
`position` order); loader (inserts, updates names, marks closed, never deletes, idempotent,
fixed ids); generator build on a tiny synthetic pair of rows (cleaning, kept ids, closed);
search by street, ward and review; dedup kind; export columns; admin walk-throughs 1–6,
8–9 through the services (columns, defaults, messages, map link, photo section, Thêm ảnh
preset, read-only unit pages); kit Điểm; canary; `SYNC_TABLE` and owner-text checks.

## Deferred
A map view and "near me" (UI, Phase 9; its endpoint adds the hidden fixtures'
coordinates to the canary's secret texts, since the text scan looks for names and
ids only); places as a RAG source (Phase 8); a
history of visits (only the latest is kept: owner, 2026-12-29); old district names and old-to-new ward lookup;
links from places to people; opening hours as a field. The price of a place, what is near, and the import:
[small-gaps.md](small-gaps.md) → 1.

Decisions (owner, 2026-12-14): a Muốn đến / Đã đến status (since 2026-12-29 with the latest visit: Rules → Last visit); a fixed
type list with Quán nước for cafés and bars; the "Mở trên Google Maps" link; the address
as street (free text) plus ward and province picked from the official list; photos shown
on the place's page with a Thêm ảnh link; downloading the official lists from the
statistics office site; Claude updates the list when told of a change.
