# Plan: what is near, and coordinates from a Google Maps link

**Goal**: from a place, or from pasted coordinates, the owner sees their own places nearby, nearest first; the box Tọa độ also takes a long Google Maps link.
Spec, read first: `docs/modules/small-gaps.md` → How the owner uses it (2), 1. Places → Nearby and "Coordinates from a link", API, Texts, Privacy. No model, no migration, no dependency, nothing sent anywhere. After `gaps-3-price.md`.

## Code
- `backend/shared/geo.py`, pure:
  - `distance_m(a, b) -> float`, haversine with the mean radius 6 371 008.8 m, points as two `Decimal` or `float`; never fails for rounding (clamp before `asin`).
  - `distance_text(metres)`: below 995 m "350 m", to 10 m ("0 m" for the same point); from there "1,0 km", one decimal with a comma, 10 km and more too.
  - `link_coordinates(text) -> tuple[str, str] | None` for a text that starts with `http://` or `https://` (any case): the point after `!3d<lat>!4d<lon>`, else `query=` or `q=` with exactly two numbers (`urllib.parse`, `%2C` and a space too). More than one `!3d` point that are not the same: None. `@…` never counts. Length ≤ 2 000 before any pattern; nothing is opened.
- `location/services.py` `parse_coordinates`: ≤ 2 000 characters first (`InvalidCoordinates`); a link goes through `link_coordinates`, None → new `LinkWithoutPoint` (field `coordinates`) with the message "Short map link" of the spec; the range and the rounding stay one rule for both. The place's page, the API and later the import get it by this function alone; the help text as in the spec.
- `location/selectors.py`:
  - `nearby(point, *, mode, radius_km, place_type=None, status=None, exclude=None) -> list[NearbyPlace]` (place, metres): places this mode sees with coordinates, within the radius (≤), by distance, then name, then id, the first 100. First a rough box in the database (latitude; longitude only where the box does not cross ±180° or a pole), then the exact distance in Python.
  - `same_ward_without_coordinates(place, *, mode, place_type, status)`: by name, without the place itself, at most 100.
  - Radius: one enum or constant for 1, 3, 5, 10, 30 with 3 as default, used by the page and the API.
- `location/admin.py` and `templates/location/nearby.html`:
  - Page "Gần đây" at `place/nearby/` through `get_urls`, permission to view places, `StaleFormMixin`'s mode rule as on the other pages. `<title>` is fixed, the place's name only in the page.
  - `GET ?place=<id>` from a place, with `radius`, `type`, `status` in the address (ids and fixed words only); an unknown value of these is the default, an unknown or hidden place 404 as elsewhere.
  - `GET` without a place: the box Tọa độ and the choices. `POST` with typed coordinates: the same page with the results, the box keeps what was typed; the coordinates never stand in an address or a log.
  - Rows: Tên (link to its page), Loại, Khoảng cách, Điểm, Giá, Trạng thái; under them "Khoảng cách tính theo đường chim bay.", then "Cùng phường/xã, chưa có tọa độ" when there is one. Texts for nothing found and for a place without coordinates as in the spec (such a place still shows its ward list).
  - The place's page has "Có gì gần đây" beside "Mở trên Google Maps", also without coordinates; the list of places has the button "Gần một chỗ".
- `location/api.py`: `POST /api/places/nearby`: exactly one of `place` and `coordinates` (else 422 with a text), `radius_km` one of the five, `place_type`, `status` → `{places: [{place, distance_m}], same_ward: [place]}`, `distance_m` a whole number. It writes nothing. It must not be taken for `/api/places/{entry_id}`.

## Tests first
- `shared/tests/test_geo.py`: known distances (0; one degree of latitude; two cities ± 0.5 %; both sides of 180°; a pole); symmetric and never NaN (property); the text at 0, 4, 5, 344, 994, 995, 1 049, 1 050, 30 000 m. Links: a place link with `/@10.1,106.1,17z/data=…!3d10.7723!4d106.698` gives the `!3d` point; `query=10.7723%2C106.698`; `q=10.7723,106.698`; `maps?q=Phở Gió` → None; only `@` → None; a short link → None; two different `!3d` → None; 100 000 characters at once.
- Services: box and API take the link, keep six decimals; the message for a short link; a link out of range is the old message.
- Selectors: the edge of the radius in and just outside; the order with equal distances; 101 places give 100; the filters; a trashed place never; without `exclude` the place itself would be there; the box around ±180° and near a pole loses none (compare with the plain loop, property).
- Page: from a place, from typed coordinates, each empty state, a place without coordinates with and without a ward; coordinates in no URL, redirect or log; a name with `<` escaped.
- API: both ways, both given, none given, another radius, an unknown place 404 with the body of the others.
- Canary: probe of the new address; `test_owner_text.py`.

## Checks to run
`backend/shared/tests`, `backend/apps/location/tests`, `backend/tests/test_architecture.py`, `test_owner_text.py`, `test_api.py`; the canary scan with `-k "place or location"`; the light `check.py` steps.

## Done when
On a place "Có gì gần đây" lists the others nearest first, and a pasted long Google Maps link fills the coordinates. A behaviour the spec leaves open: stop and report.
