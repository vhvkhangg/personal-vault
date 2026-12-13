# Plan 6.2 — Ledger entries

Spec: [modules/finance.md → Slice 2](../modules/finance.md). Every rule, text, label and
walk-through is there; copy the texts exactly (Messages, Admin, Export).

## Goal
The owner records Thu, Chi and Chuyển tiền in admin and the API (PRIVATE mode), sees each
wallet's balance, browses and filters the ledger, and exports it; the slice 1 guards
(closed wallet, fixed currency, category in use) hold.

## Approved ask-first items (owner, 2026-12-13)
- New table `finance_ledgerentry` (schema migration, reversible to zero) and the new sync
  record type `finance.ledgerentry` (its own `rev`, like `people.credit`): no change to
  the bundle format. No dependency, no privacy-rule change, no data migration; if the
  work seems to need one, stop and report.

## Settled with this plan
- `LedgerFlow(TextChoices)`: `EXPENSE = CategoryFlow.EXPENSE.value, "Chi"`,
  `INCOME = …, "Thu"`, `TRANSFER = "transfer", "Chuyển tiền"`.
- `LedgerEntry` fields and constraints as the spec's Model; `NOTE_MAX_LENGTH = 200`
  (`CharField`, blank). `wallet`/`to_wallet` `related_name="+"`. Index on
  `(wallet, occurred_on)` and `(to_wallet, occurred_on)`. Message constants next to the
  model, shared by constraints and services (`AMOUNT_LIMIT_MESSAGE` may rename
  `WALLET_AMOUNT_LIMIT_MESSAGE`).
- One checker, `_checked_entry(*, mode, now, values) -> LedgerEntry fields`, used by
  create and by update on the merged values (Pattern: none, one function). Order: mode →
  resolve wallets, category (404s) → closed (old and new wallets) → shape → amounts in
  each wallet's currency → transfer amounts → date. Amount parsing reuses
  `shared.money.parse_amount`, with "> 0" added in the service.
- `shared.money.display_rate(*, amount, minor_units, code, to_amount, to_minor_units,
  to_code) -> str`: exact `Fraction`, oriented so the number is ≥ 1, rounded half-up to
  4 decimals, trailing zeros and a bare point dropped, whole part grouped as
  `display_amount`; equal codes → `""`.
- Balance: `wallet_rows` annotates `balance` = `opening_balance` + four `Coalesce(Sum)`
  subqueries over `ledger_rows(mode=…)` (Thu in, Chi out, transfer out by `wallet`,
  transfer in by `to_wallet`). PUBLIC mode never reaches it (no rows).
- `ledger_rows`: PUBLIC → `.none()`; PRIVATE → `wallet__deleted_at__isnull=True` and
  (`to_wallet__isnull=True` or `to_wallet__deleted_at__isnull=True`). Guards read
  `LedgerEntry` rows naming the wallet without the live filter, through a selector
  (`wallet_entry_dates(wallet_id, *, mode)` → earliest date or `None`).
- `delete_category`: children first (`CategoryInUse`), then
  `ProtectedError` → `CategoryHasEntries`.
- `update_wallet`: `WalletCurrencyFixed` when the currency changes and any entry names
  the wallet; `WalletStartAfterEntries` when `opened_on` > earliest entry date.
- Record label map: `"finance.ledgerentry": "Giao dịch"`. Outbox completeness:
  `"finance.ledgerentry": RECORD`.
- Admin script `finance/static/finance/ledger-form.js`, the style of
  `category-parent.js`: show/hide rows by Loại and filter category options by a
  `data-flow` attribute on each option.

## Files and functions
1. `shared/money.py`: `display_rate`.
2. `finance/models.py`: `LedgerFlow`, `LedgerEntry`, constants; `Wallet.closed`
   help text. `migrations/0004_ledger.py`.
3. `finance/selectors.py`: `ledger_rows`, `list_ledger_entries`, `get_ledger_entry`,
   `LedgerEntryNotFound`, `wallet_entry_dates`, the `balance` annotation in
   `wallet_rows`.
4. `finance/services.py`: the new errors, `create_ledger_entry`, `update_ledger_entry`,
   `delete_ledger_entry`, `LEDGER_FIELDS`; guards in `update_wallet`, `delete_category`.
5. `finance/schemas.py`: `LedgerIn`, `LedgerPatch` (extra forbid), `LedgerOut`;
   `balance` on `WalletOut`. `finance/api.py`: `ledger_router` (paged with
   `LimitOffsetPagination`, as `people`), mounted at `/api/ledger` in `config/api.py`;
   error mapping as the existing finance errors (400, 404).
6. `finance/admin.py`: `LedgerEntryAdmin` (form, columns, filters, date hierarchy,
   service save/delete and bulk delete), wallet "Số dư" column, "Giao dịch" link and
   "Số dư hiện tại", the category delete page for entries.
7. `finance/exports.py`: `ledger` exporter; `Số dư` column in `wallets.md`.
   `finance/apps.py`: register it.
8. `vault/selectors/outbox.py`: the label. `backend/tests/canary/factory.py` and
   `probes.py`: entries and probes. `backend/tests/test_outbox_complete.py`,
   `test_migrations.py`: the new table and services.

## Tests first (one line per rule)
- `display_rate`: USD→VND and VND→USD both read "1 USD = 25 400 VND"; 4 decimals,
  zeros dropped; equal currencies ""; hypothesis: the shown value is within 0.00005 of
  the exact ratio.
- amounts: "45000" VND ok; "0", "-1", "1.5" VND, "1.234" USD, "1.500.000" refused with
  `InvalidLedgerAmount`; 10^15 minor units → amount-limit message.
- note: trimmed, NFC; 201 characters → `InvalidLedgerNote`.
- shape: Chi with a Thu category, Thu without category, transfer with a category, a
  transfer to the same wallet, Chi with `to_wallet` → the spec's messages.
- transfer: same currency empty `to_amount` takes `amount`; a different value →
  `TransferAmountMismatch`; across currencies empty → `TransferAmountNeeded`.
- date: empty → today in Asia/Ho_Chi_Minh (`NOW` is already the 13th); tomorrow →
  `InvalidLedgerDate`; before either wallet's `opened_on` → `LedgerBeforeWalletStart`.
- closed wallet: create, update (old or new wallet closed), delete → `WalletClosed`.
- wallet guards: currency change with one entry (also with the other wallet trashed)
  → `WalletCurrencyFixed`; without entries still works; `opened_on` after the earliest
  entry → `WalletStartAfterEntries`, on that date ok.
- category: delete with children → `CategoryInUse`; with an entry → `CategoryHasEntries`;
  rename and move a used category ok.
- update: only given keys; merged transfer→Chi needs `category` and nulls; a wallet of
  another currency without `amount` → `LedgerAmountNeeded`; explicit null date refused;
  `{}` writes nothing and records nothing.
- balance: opening + Thu − Chi, transfer both sides, across currencies; the other wallet
  trashed → its transfer leaves both balances and lists, restore brings it back; purge
  deletes the entries.
- list: newest first (date, then id); filters wallet (either side), flow, top category
  with children, child category, `from`/`to`.
- PUBLIC mode: list empty, detail 404, every write `FinanceNeedsPrivateMode` before
  lookup (same answer for a real and a random id); wallet balances absent.
- API: each endpoint through the test client (201/200/204/400/404, paging, `balance`
  on wallets), OpenAPI snapshot updated.
- outbox: create/update/delete record `finance.ledgerentry` with a rev chain; wallets'
  revs do not move; purge of a wallet records the wallet's tombstone only.
- export: `ledger.md` columns and order, category path, rate column, trashed wallet's
  entries absent, PUBLIC-only export has no rows; `wallets.md` "Số dư".
- admin: walk-throughs 1–6 of the spec (form defaults, labels and help texts, the
  wallet list "Số dư" and link, the rate on the change form, the messages on the form,
  the empty-wallet help, "Cần ngày giao dịch." for an emptied date on change, no search
  box, the category delete page with entries, delete through the service); owner-text guard passes for the new model; label map covers the new entity.
- sync: a received `LedgerEntry` applies as a record; a category tombstone with a
  local entry using it becomes a conflict (existing path, one test).
- canary: the spec's fixtures and probes for every ledger endpoint and filter.
- migrations: forward and back to zero.

## Risks
- `Sum` over an empty set is `NULL`: use `Coalesce(…, 0)`; and `to_wallet` nullable
  joins: test the live filter with Chi rows (no `to_wallet`).
- The outbox completeness script closes the wallet early: create entries before that
  step.
- The admin category delete page today lists protected children by name; with entries
  it must show the message and link, never entry ids.

## What the owner can use
Admin: Tài chính → Giao dịch to record spending, income and transfers; Ví shows today's
balance with a link to each wallet's entries; the export has `ledger.md`.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md` (Giao dịch) when closing.

## Review
Round 1 (Claude, 2026-12-13), on `a183e19`. The spec gained two lines from it
(finance.md → Slice 2: Use cases, `update_ledger_entry`; Messages, `CategoryHasEntries`).

1. **Important**: `services.py:496-508` and `admin.py:509-512`. A same-currency
   transfer's `to_amount` is kept from the old row when not given, so
   `PATCH /api/ledger/{id} {"amount": "2500000"}` on a 2 000 000 VND transfer
   Ngân hàng A → Tiền mặt answers 400 `TransferAmountMismatch`. The admin only escapes
   by adding `to_amount: None` itself (the rule in two places). Fix: in `_checked_entry`,
   when `to_amount_text is _UNCHANGED_AMOUNT` and the new `wallet` and `to_wallet` share
   one currency, set it to `None` (it then takes `amount`). Drop the admin's
   `"amount"` trigger; keep the `flow` one (transfer → Chi). Test it through the service
   and the API.
2. **Important**: `admin.py:509-512` with `services.py:496-499`. Moving an entry to a
   wallet of another currency in the change form, with the amount text unchanged
   (`12.50` from Ví USD to Ví EUR), sends no `amount`, so the form answers
   `LedgerAmountNeeded` on every save, even after retyping `12.50` (not in
   `changed_data`). The only way out is typing `12.5`. The same applies to `to_wallet` and
   `to_amount`. Fix: in the change branch of `values()`, send `amount` whenever
   `wallet` is in the changes, and `to_amount` (when not empty) whenever `to_wallet` is.
3. **Important (test gap)**: `tests/test_ledger_http.py`. No test saves an admin change
   form successfully, which is how item 2 got through. Add one test through
   `/admin/finance/ledgerentry/<id>/change/`: (a) the amount of a same-currency transfer
   (`to_amount` follows); (b) a transfer turned into Chi with a category and the `to_`
   fields emptied; (c) a Chi moved to a wallet of another currency with the same amount
   text. Assert the stored values and one outbox change each.
4. **Important (privacy test gap)**: `tests/canary/probes.py:494-503`. The
   `include_private=true` export probes (the positive control) leave out `ledger`, so a
   ledger export that dropped its rows or ignored `include_private` would still pass.
   Fix: build both module tuples from `EXPORTERS.all()` (plus `"nothing"` for the
   differential), so a new exporter cannot be missed.
5. **Important (owner experience)**: `services.py` `CategoryHasEntries`. A category whose
   only entries belong to a wallet in the trash cannot be deleted, and its "Giao dịch" link
   opens an empty list, a dead end. Fix: the new text in the spec's Messages table (it
   says the trashed wallet's entries come back with the wallet); assert it in the
   category delete test, with one entry in a trashed wallet.

Nits (fix while there):
- `selectors.py:137-139`: use `vault.visible_links(rows, mode=mode, ends=("wallet",
  "to_wallet"))` after the PUBLIC `.none()` (a null `to_wallet` passes through the LEFT
  JOIN; the existing every-combination test proves it), so the link rule lives once.
- `services.py:500-505`: the `to_amount_text = None` fallback and the two `is not None`
  checks are always true once the shape is checked; simplify with item 1. Define
  `_UNCHANGED_AMOUNT` above `_checked_entry`.
- `services.py:451`: a ledger amount raises `WalletAmountOutOfRange`; rename it
  `AmountOutOfRange`-style (e.g. `FinanceAmountOutOfRange`) for both, same text.
- Loại shows Django's blank "---------" choice; picking it hides every category and the
  transfer fields. Drop the blank choice (the default is Chi).
- `tests/test_ledger_http.py:130`: assert the help texts of Số tiền, Số tiền nhận, Ghi
  chú and the change-form Ngày ("Không sau hôm nay.").
- Canary: add one transfer into the wallet that is later trashed (the `to_wallet` side)
  and one POST transfer probe with a PRIVATE `to_wallet` and `category` id.
