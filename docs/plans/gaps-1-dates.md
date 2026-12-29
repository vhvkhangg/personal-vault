# Plan: the API takes a date only as text

**Goal**: a date sent to the API is `YYYY-MM-DD` and nothing else; a number is refused instead of becoming 01/01/1970.
Spec, read first: `docs/modules/small-gaps.md` → 6. Dates in the API (every text word for word). No model, no migration, no dependency, no page changes.

## Code
- New `backend/shared/api_date.py`, pure (no Django, no app):
  - `ApiDate = Annotated[date, BeforeValidator(…)]`: only a `str` that fully matches `[0-9]{4}-[0-9]{2}-[0-9]{2}` and is a real day; no spaces cut, no other digits than ASCII, no `date`, `datetime`, number or bool.
  - `ApiDateTime = Annotated[datetime, BeforeValidator(…)]`: only a `str`: the same day, optionally with `THH:MM` or `THH:MM:SS`, then optionally `Z` or `±HH:MM`. A day alone is its midnight.
    With a zone it is aware, without one naive: `feed.services._published_at` then reads it as Vietnam time, as today.
  - Both refuse with `PydanticCustomError` and a fixed text without the value sent: "Ngày ghi như 2026-12-29." and "Ngày ghi như 2026-12-29 hoặc 2026-12-29T08:30." A length check comes before the pattern.
- Every date the API **takes** uses them, `| None` where it is so now: the input schemas of `finance` (`LedgerFilters` too, with its aliases) and `people`, `ArticleIn` and `ArticlePatch` (`ApiDateTime`), the query `since` of `/api/feed/items`, the `due_on` in the path of a repeat's turn. The schemas that only answer (`…Out`) stay as they are.
- What a service does with a missing or null date does not change. The status of a refused input stays 422 in Ninja's shape.

## Tests first
- `shared/tests/test_api_date.py`: taken: `2026-12-29`, `2024-02-29`, `0001-01-01`; for the time also `2026-12-29T08:30`, `…:15`, with `Z`, `+07:00`, `-05:30`.
  Refused, both types: `0`, `"0"`, `1735430400`, `1.5`, `true`, `""`, `"2026-12"`, `"29/12/2026"`, `"2026-1-2"`, `"2026-02-30"`, `" 2026-12-29"`, a line break at the end, full-width digits, `"20261229"`, a very long text; for the day also `"2026-12-29T00:00"`; for the time also a fraction of a second, `T24:00`, `+99:00`, a space in place of `T`. The message is the fixed text and never holds the value.
  A property test: any real day as `isoformat()` comes back as itself; any integer or float is refused.
- API, one case per place that takes a date (parametrised over the operations, with real records): the number `0` in a body and `0` in a query or path answer 422 with the text, and nothing is written; the right text works as before.
- `backend/tests/test_architecture.py`: walks the parameters and bodies of every operation of the API (nested schemas, lists and optionals too) and refuses a plain `date` or `datetime`; the failure names the field and says "use shared.api_date". A small made-up schema with a plain date in a list proves that the walk finds one.
- `test_owner_text.py` knows the two texts, if it lists such messages.

## Checks to run
`backend/shared/tests`, the API tests of `finance`, `people` and `feed`, `backend/tests/test_api.py`, `test_architecture.py`, `test_owner_text.py`; the canary scan with `-k "ledger or recurring or feed or people or budget"`; the light `check.py` steps.

## Done when
No operation of the API takes a date in another way, and every existing test passes without a loosened assertion. An existing caller or test that sends another form: name it in the answer. A behaviour the spec leaves open: stop and report.
