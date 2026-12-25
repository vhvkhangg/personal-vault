# Wallet checks: two things the browser try showed

Goal: on a narrow window the reason of a hint is seen without scrolling sideways, and the two buttons under a result look alike.
Spec: `docs/modules/finance.md` → Wallet checks → Admin. Nothing else changes: no text, no address, no figure.

## Change (`backend/apps/finance/templates/finance/`)
- `wallet_check_entries.html`: with `show_hint`, "Gợi ý" is the **first** column (head and rows), before "Ngày"; its cell gets `min-width: 12rem`. Without `show_hint` the table stays as it is.
- `wallet_checks.html`: "Ghi khoản còn thiếu" (a link) and "Xóa lần đối chiếu này" (a button) have the same height, padding and text size and stand on one line, in the
  light and the dark theme. Inline style as the rest of the page; `ledger_duplicates.html` shows how its buttons do it.

## Tests (first)
- `test_wallet_checks_http.py`: the head of the hints table starts with "Gợi ý" and each row with its text; the table of transactions has no such column. Fix the indexes of the tests that read cells of the hints table.

## Checks to run
The finance tests, `test_architecture.py`, `test_owner_text.py`, the light steps of `check.py`.

## Ask-first items
None.

## Done when
The tests above pass and nothing outside the two templates and the test file changed.
