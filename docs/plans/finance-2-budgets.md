# Plan: a budget per category and month

**Goal**: the owner sets an amount for a Chi category once, sees what is left, and is told from 80% on.
Spec, read first: `docs/modules/budgets-repeats-mail.md` → Slice 2, Where it all goes; `docs/modules/finance.md` → Slice 1 (categories); `.claude/skills/migration-review/SKILL.md`. Pattern for a synced record: `WalletCheck`; for a page of the ledger admin: `duplicates_view`.
Approved by the owner (2026-12-28): the spec, with a new synced record (no real data exists; the bundle format stays). No dependency.

## Code
- `Budget` in `finance/models.py` as in the spec; constraints: unique (category, currency, month); `amount` and `month_amount` each null or 0 ≤ x < `AMOUNT_LIMIT`, not both null (0 means "no budget", null "nothing set here"); `month` a first day in 1900–2100. One migration, only adding the table. Label "ngân sách".
- `shared/ids.py` stays. `vault.insert_record(row, *, rev=None)`: like `save_record`, a `rev` only when it is worked out, and it is used only when this machine's outbox has no change of that id yet, else a new one: a record made again after a delete must not carry a version the other machine already knows, which sync would drop without a word. Id: `next_rev(category.pk, f"budget:{currency.pk}:{month}")`; first `rev`: `next_rev(id, "<amount>:<month_amount>")`; a change: `next_rev(old rev, the same text)`.
- `finance/budgets.py` (reads and pure rules):
  - `amount_for(rows, month)`: the `month_amount` of that month, else the newest `amount` at or before it, nulls skipped; 0 is "no budget".
  - `budget_page(*, mode, month, currency_id)`: the tree of Chi categories in the order of the category list, each with amount, `only_this_month` (it comes from `month_amount`), spent, left, state, spent the month before; the total as the spec says. Spent comes from `ledger_rows`, a top category with its children.
  - `BudgetState`: ok, low (`spent * 100 >= amount * 80`), used up, over; whole numbers only. One function words a state for the page and one for the line after saving.
  - `passed_budgets(*, mode, month)` for the home page.
- `services/budgets.py`: `set_budgets(*, mode, now, month, currency_id, amounts: Mapping[UUID, str | None], only_this_month) -> SavedBudgets(changed, kept)`; `kept` is the later months left as they are. Only a value that differs from what holds for that month is a change. "Từ tháng này trở đi" sets `amount` and empties `month_amount` of the month's row; "Chỉ tháng này" sets `month_amount` and leaves `amount`. No other row is touched. All in one transaction, or nothing; no change writes nothing.
- Admin: `budgets_view` (mixin of the ledger admin, `ledgerentry/budgets/`), its template, the button "Ngân sách" on the ledger list. POST carries a token over the month shown, this month, the currency, `record_token` of the Chi categories and of all rows of that currency (an empty currency must not look like another empty one): another state, a page left open into the next month included, refuses with the text "Changed meanwhile". A refused amount: 200, its text at that box, nothing saved, all typed text kept. After saving, back to the same month. Past months: text in place of boxes, no "Lưu".
  A month outside 01/1900 … 12 ahead, or unreadable: this month with the text of Month. Unknown currency: VND. That is for GET only: a POST or PUT whose month (a first day) or currency is missing or unknown is refused and writes nothing.
  `CategoryAdmin`: the token of the delete confirmation takes in the budgets of the category (`_delete_token`), so one that came by sync meanwhile refuses the delete.
- The month report's "Chi theo danh mục" gains the two columns (kind Tháng only; "Chung" shows "—"); the report's API does not change. After add **and** change of a Chi in the ledger admin: the lines of the spec, a warning when passed, else information.
- Home page: template tag `finance_box` in `finance/templatetags`, placed in `portability/templates/admin/index.html` under the sync line; nothing without the permission to see transactions.
- API: `GET /api/budgets?month=&currency=<id>` (default this month, VND) → `{month, currency, editable, budgets: [{category_id, name, parent_id, amount, only_this_month, spent, left, state, spent_before}], total}`; `PUT` as in the spec → the same answer. A category twice in one body: 422. The body's `amount` is text or null.
- Sync: `register_together` (amount, month_amount), `register_amounts`, `RECORD_LABELS`, `SYNC_TABLE`, `NO_EDIT_CHECK` (reason: every pair of amounts is valid, and taking an old month back out of a backup is the owner's own choice), the service in `test_outbox_complete`, the exact lists in `test_comparison` and an example in `test_take_back`. `docs/data-model.md` is not yours.

## Tests first
- `amount_for`: a property test against a list of months worked out by hand, with random orders of both ways of setting, amounts and empties; what a month before the change had never changes.
- Set alone on a month that starts an amount (the months after keep it), on one in the middle, twice, then "từ tháng này trở đi"; emptied alone and emptied from here on; two months alone side by side; a box left as it is while another changes the other way; the month 12 ahead; emptied, then set again. The message about a later month: once per category, its first month.
- Refused: last month, 13 ahead, a Thu category, a missing one, 0, -1, `3.000.000`, `3 000 000`, half a đồng, too large; one bad among three good writes nothing. USD with cents.
- Spent: children, "Chung", Thu and transfers left out, a wallet in the trash, another currency, the first and the last day. 79.9, 80, 99.9, 100 and 100.1%. The total with a budget on the top, on a child only, on both.
- Page: walk-throughs 3, 4 and 5, every text of the spec, "chỉ tháng này" at the box, tree order, "Tiền tệ" shown and not, no category, a stale page, one open over a month's end, a POST with a broken month or currency, typed text kept, `<b>` in a name escaped, GET writes nothing, no permission 403.
- After saving: category and top category, one line when the category is a top one, none under 80%, another month, no line for Thu and transfers. Home: none, one, five and seven passed; no amount in it.
- Report: the two columns for kind Tháng only, "—" without a budget, per currency. A budget in a currency whose wallets are all closed is still reachable.
- Sync, two machines: the same change on both is no conflict; two amounts are one conflict and both choices work; February set alone here and "trở đi" there: one conflict, and after each choice March and April are right on both; a category held back by a name clash, its budget answered "Giữ bản máy này", the category restored, the budget set again: it is never lost in silence; the delete confirmation of a category with a budget that came meanwhile; a category deleted there with a budget here, and one edited meanwhile (both orders); the other machine shows the same page after the sync.
- API shape, 400, 404, 422, all or none. Canary: the record, the page, the box, both endpoints. Migration forward and back.

## Checks to run
`uv run pytest backend/apps/finance backend/apps/portability backend/tests/test_*.py`; in `backend/apps/sync/tests`: the new tests, `test_round_trip`, `test_pick_fields`, `test_comparison`, `test_take_back`; `backend/apps/vault/tests` with `-k outbox`; canary with `-k "finance or ledger or budget or index"`; the light `check.py` steps.

## Done when
Every rule and text has a passing test and no sync, privacy or money rule lost one. No existing migration is changed. A behaviour the spec leaves open: stop and report.
