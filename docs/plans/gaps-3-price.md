# Plan: the price of a place

**Goal**: a place can have a price or a price range ("50.000 – 80.000 VND"), seen in the list, on its page and by the assistant, and filtered.
Spec, read first: `docs/modules/small-gaps.md` → 1. Places → Price, API, Texts (Giá; Price), Where it goes. Not in this plan: import and export (plan 5).
Approved: one additive migration on `Place`: `price_low`, `price_high` (`PositiveBigIntegerField`, null), `currency` (FK `vault.Currency`, PROTECT, null), and check constraints. No dependency; the bundle format version stays.

## Code
- New `backend/shared/price.py`, pure:
  - `parse_price(text, *, minor_units) -> tuple[int, int | None] | None` (empty text: None) and `price_text(low, high, *, minor_units, code) -> str`, `price_input(low, high, *, minor_units) -> str` for the box, which `parse_price` reads back to the same numbers.
  - One number or two with `-` or `–` between, spaces around it allowed. Length ≤ 60 checked before any pattern. Only ASCII digits.
  - A currency without small units: `.`, `,` or one space groups thousands, one kind in one number, groups of exactly three; digits alone are fine. Others: `.` is the decimal mark (at most `minor_units` digits), `,` groups the same way.
  - `k` or `K` right after a number: times 1.000, on both numbers or on none. With a decimal currency `1.5k` is 1,500.00; without small units `1.5k` is refused.
  - Low above high, a sign, anything else, or a number at `AMOUNT_LIMIT` (`shared/money.py`) → one `ValueError` class. Low equal to high → one price. The conversion to minor units goes through `parse_amount`.
- `location/models.py`: the three fields, labels "giá thấp nhất", "giá cao nhất", "tiền tệ"; constraints: all empty, or low and currency set; high null or above low.
- `location/services.py`: `price` (text) and `currency` (id) join `PLACE_FIELDS`; `clean_place_fields` turns them into the three columns. An error class `InvalidPrice` (field `price`) with the message of the spec. Price empty → all three empty. A price without a currency: the place's own, else VND. Only the currency sent: the present price as text, read again in the new currency. An unknown or hidden currency: the not-found error of reference lists. Neither key sent: nothing changes.
- `location/selectors.py`: `select_related` the currency; the choices of the filter that are in use; `currencies(mode)` for the box, as `countries` is.
- `location/admin.py`: boxes Giá and Tiền tệ after Tọa độ ("Mở trên Google Maps" keeps its place), Tiền tệ starts at VND on a place without a price, help as in the spec; column "Giá" after Điểm ("—" when none), sorted by nothing. Filter "giá" with the six ranges by `price_low` of VND places, only those in use; a value it does not know shows nothing, as `_filter_uuid`.
- `location/api.py`, `schemas.py`: `price` and `currency` in and out (`price` answers the text of the box, "" when none; `currency` its id or null).
- `chunk_sources.py`: ("Giá", the shown text) after Quốc gia; `select_related` the currency.
- `location/apps.py`: `price_low`, `price_high`, `currency_id` registered together, so that a conflict is one choice. A currency in use is refused where reference lists refuse a deletion: look at how `Place.country` is counted, and do the same.
- Sync: do what the last added columns of `Place` needed in `sync` (`last_visited_on`), a foreign key as `country_id`. The comparison page shows the two amounts as money and not as minor units, as finance's fields do.

## Tests first
- `shared/tests/test_price.py`, a table: VND `45.000` `45,000` `45 000` `45000` → 45000; `50.000 - 80.000`, `50k-80k`, `50K – 80K` → both; `0` → 0; `70-70` → one; USD `12.34`, `1,250.50`, `1.5k`; KWD three decimals. Refused: `45.00`, `4.5000`, `45.000,5`, `1.000 000`, `50-80k`, `50k-80`, `80-50`, `-5`, `+5`, `5đ`, `1e3`, `١٢`, `5 - `, `1-2-3`, `12.345` in USD, `.5`, 10^15, a text of 100 000 characters (at once).
  Property: for any low ≤ high and any of 0, 2, 3 small units, `price_input` reads back; the shown text of 0 is "Miễn phí", of 0 to 50.000 "0 – 50.000 VND".
- Services: each rule above; the constraints refuse a direct write; a change of only the price records one outbox row; the same price typed another way writes nothing.
- Admin: saved from the form, wrong text keeps what was typed with the message at the box, the page shows it again in the form it can read; the column; each range of the filter with places at its two edges (0, 49.999, 50.000, 99.999, 100.000, 199.999, 200.000, 499.999, 500.000), a USD place in none of them; an unknown filter value.
- API: in, patch of the price alone, of the currency alone (VND 50000 → USD, USD 4.50 → VND refused), null and wrong types with nothing written.
- Assistant: the text holds "Giá: 50.000 – 80.000 VND"; a changed price indexes the place again.
- Sync: the price travels; changed on both machines → one conflict with one choice for the three; a currency missing on the other machine behaves as a missing country.
- Migration forward and back; `test_owner_text.py`, `test_outbox_complete.py`; the canary's place probes send a price.

## Checks to run
`backend/shared/tests`, `backend/apps/location/tests`, the tests of `sync`, `assistant` and `vault` reference lists that you touch, `backend/tests/test_migrations.py`, `test_owner_text.py`, `test_architecture.py`; the canary scan with `-k "place or location or reference"`; the light `check.py` steps.

## Done when
"50k-80k" typed on a place reads "50.000 – 80.000 VND" in the list and on its page after a reload. A behaviour the spec leaves open: stop and report.
