# Possible duplicate transactions: what trying it in a browser showed

Small job after `ledger-duplicates.md`, which is built. No behaviour changes.

Read: `backend/apps/finance/templates/finance/ledger_duplicates.html`; `next_rev` in `backend/shared/ids.py`;
`test_opposite_deletes_of_marked_rows_brought_back_by_new_entry_raise_conflicts` in `backend/apps/sync/tests/test_round_trip.py`.

1. Template: the groups touch each other, so the "Không trùng" button of one group sits right on top of the next group's table and the wrong
   one is easily pressed. Space between a table and its own button (about .5rem) and clearly more after each group (about 2rem), with
   inline styles as the page already does.
2. Template: on a phone's width the amount breaks into three lines ("45 / 000 / VND"). `white-space: nowrap` on the amount cell; the table already scrolls sideways.
3. The test named above would pass without its marking step, and its `gone` is always empty: replace the `gone` assertion with one, on each machine before its delete, that exactly A and B carry the mark.
4. Docstring of `next_rev`: `change` must name everything else the change depends on (for example the id of the deleted row), otherwise two different changes pass for one.

Tests: none new for 1 and 2 (looks only). Run `backend/apps/finance/tests/test_duplicates_http.py`, the test of 3 and `backend/shared/tests/test_ids.py`.
Ask-first items: none. Done when the four points are in and the focused tests and light checks pass.
