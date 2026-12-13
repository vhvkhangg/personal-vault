# Plan 6.1 — Wallets and categories

Spec: [modules/finance.md → Slice 1](../modules/finance.md). Recipe:
[adding-a-module.md](../adding-a-module.md); `apps/people` is the example to copy from
(Platform for categories, Person/Account for wallets).

## Goal
A new app `finance` with `Wallet` (an entry) and `Category` (a synced list), usable in
admin and the API in PRIVATE mode only; nothing of it shows or is written in PUBLIC mode.

## Approved ask-first items (owner, 2026-12-13)
- New app label `finance` (permanent, ADR-0001) and its migrations: the tables, and a
  data migration that seeds the categories (insert-only, fixed ids).
- No dependency, no privacy-rule change, no sync-format change. If the work seems to need
  one, stop and report.

## Settled with this plan
- **Money** (`shared/money.py`, pure): `parse_amount(text, *, minor_units) -> int` accepts
  the outer-trimmed form `-?\d+(\.\d+)?` with at most `minor_units` decimals ("12.3" USD
  → 1230; "-0" → 0); refuses "", "+1", "1,000", "1e5", ".5", "1." and spaces inside
  (`InvalidAmount`), and |value| ≥ 10^15 (`AmountOutOfRange`; both pure exceptions, which
  the finance services turn into `VaultError`s with a fixed `public_message`).
  `format_amount(value, *, minor_units) -> str` always writes `minor_units` decimals
  (1000 USD-minor → "10.00", VND 1500000 → "1500000", -5 → "-0.05").
- **Wallet**: `opened_on` default `timezone.localdate(now)`; 1900-01-01 ≤ `opened_on` ≤
  2100-12-31; `note` NFC and trimmed. A currency change without a new opening balance
  re-parses `format_amount(old, old units)` with the new units (refused if it no longer
  fits); with both given, the new text is parsed with the new currency.
- **Sensitivity**: `register_kind(Wallet.entry_kind(), public_by_default=False,
  public_pin_allowed=Q(pk__in=[]))`; `vault.set_sensitivity(PUBLIC)` on a wallet is
  then refused by the existing pin check.
- **PRIVATE-mode check**: every finance service starts with
  `_require_private(mode)` → `FinanceNeedsPrivateMode` (400, "Finance is used in
  PRIVATE mode only."), before any id is resolved.
- **Category**: `CategoryFlow` values `expense` ("Chi"), `income` ("Thu"). Constraints:
  unique `(flow, normalized)` where `parent` is null, unique `(parent, normalized)` where
  `parent` is not null. Moving: the new parent must exist, be top-level, have the same
  flow, not be itself; a category with children cannot get a parent. Delete with
  children → `CategoryInUse` (400). The seed is the spec's 15 names, `seeded=True`,
  `rev=SEED_REV`, fixed UUIDv7 ids written once into the migration; skip a row whose id
  or (flow, normalized, top-level) already exists; reverse `RunPython.noop` (undoing the
  table migration drops the rows, as for reference data).
- **Ordering**: wallets: open before closed, then `WalletType` order, then
  `shared.text.vietnamese_sort_key` of the primary name; categories: top-level by that
  key, each followed by its children by that key; `flow` narrows.

## Files and functions
1. **App** `backend/apps/finance/`: `apps.py` (`FinanceConfig`, label `finance`,
   verbose name "Tài chính"; `ready()` registers the kind as above, the search source
   and the exporter), `models.py` (`WalletType`, `CategoryFlow`, `Wallet(Entry)`,
   `Category`; both `__str__` return the id; `Wallet.currency` PROTECT; `Category.parent`
   PROTECT, `related_name="children"`), `migrations/0001_initial.py`,
   `0002_seed_categories.py`.
2. **Services** `services.py`: `create_wallet`, `update_wallet` (keys `wallet_type`,
   `currency`, `opening_balance`, `opened_on`, `closed`, `note`; unknown key → error),
   `create_category`, `update_category` (keys `name`, `parent`), `delete_category`,
   `check_category_name` (for the admin form). Entries through `vault.create_entry`,
   `vault.add_names`, `vault.save_with_stamp`; currency through `vault.selectors.get_reference(ReferenceList.CURRENCY, …)`;
   categories through `vault.insert_record` / `save_record` / `delete_record`. Names
   cleaned with `vault.normalized_if_valid` (max 50) like platforms.
3. **Selectors** `selectors.py`: `list_wallets(*, mode, wallet_type, currency_id,
   closed, tag_ids)` through `vault.selectors.entry_rows`; `get_wallet`; `list_categories(*, mode,
   flow)` (`[]` in PUBLIC mode); `get_category` (`CategoryNotFound(NotFoundError)` in
   PUBLIC mode or when missing).
4. **API** `schemas.py`, `api.py`: `wallets_router` (`/api/wallets`, list with `type`,
   `currency`, `closed`, `tags`; create; detail; patch) and `categories_router` (list
   with `flow`; create; patch; delete → 204). Amounts in and out as text; the detail
   carries `currency: {id, code, minor_units}`, names, tags, favourite, timestamps like
   the people detail. Mount both in `config/api.py`.
5. **Search, dedup, export**: `search_sources.py` (`wallet_text`: the note);
   `exports.py` (`Exporter(module="wallets", title="Ví", …)`, columns as the spec, rows
   from `list_wallets(mode=mode, …)`, `private=True` on every row).
6. **Admin** `admin.py`: `WalletAdmin` with the vault admin kit (`NamedEntryForm`, trash
   on delete, live rows), opening balance as a text field shown and parsed with the
   wallet's currency; `CategoryAdmin` (add, rename, move, delete through the services;
   parent choices: top-level categories of the same flow).
7. **Wiring**: `INSTALLED_APPS`; `pyproject.toml` layer contract container
   `apps.finance`; `test_architecture.FORBIDDEN_APP_IMPORTS["finance"] = {"fiction",
   "film", "people"}`; `tests/test_outbox_complete.py`: `SYNC_TABLE` gets
   `"finance.wallet": ENTRY, "finance.category": RECORD` and the script calls every new
   write service (`check_category_name` goes in `NOT_WRITES`).
8. **Canary** `tests/canary/factory.py` `_wallets`, `_categories` (wallets of several
   types with `CANARY-PRIVATE` in names and notes, one closed, one trashed; an owner-made
   category and its child named with the canary); `probes.py`: every new endpoint and
   filter, writes included, the positive control in PRIVATE mode.

## Tests first (one line per rule)
- money: property test, `format` then `parse` returns the value for 0, 2, 3 units; each
  refused form above; the 10^15 bound both signs.
- wallet sensitivity: override (none, PUBLIC, PRIVATE) × NSFW (every combination) →
  PRIVATE; `set_sensitivity(PUBLIC)` refused.
- every finance service in PUBLIC mode → `FinanceNeedsPrivateMode`, with a real id, a
  hidden id and a missing id alike, and nothing written (no `SyncChange`).
- create/update wallet: name required; amount per currency; `opened_on` default and
  range; currency change keeps the value or is refused; empty change writes nothing.
- list order and each filter; PUBLIC mode: empty list, detail 404 (wallet, category).
- category tree: two levels, same flow, unique among siblings (top-level too), no move
  of a category with children under another, no delete with children, flow not changed.
- seed: 15 rows, fixed ids, `SEED_REV`, no `SyncChange`; running the seed twice adds
  nothing.
- outbox complete; sync: a bundle with a parent and a child category applies on the
  other machine (existing sync test helpers).
- search (`module="finance"`) and dedup kind `finance.wallet` find a wallet in PRIVATE
  mode only; export `wallets.md` empty in PUBLIC, rows with amount text and code with
  `include_private`.
- admin: saves through the services; opening balance parsed by currency.
- canary scan; migrations forward and back to zero.

## Risks
- A self-referencing `PROTECT` FK during sync apply and purge: keep the parent → child
  order the outbox already gives; the sync test above covers it.
- SQLite does not treat NULL parents as equal: the conditional unique constraint is what
  stops two top-level "Ăn uống"; test it at the database level.

## What the owner can use
Admin (PRIVATE mode): Tài chính → Ví (add, edit, close, trash) and Danh mục (the seeded
tree, add, rename, move, delete); the same through the API; export `wallets.md`.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the
canary scan covers every new endpoint; committed (no push); the report per
`implement-plan` step 6.

## Review
Round 2 (2026-12-13, on `af68a4e`). Every round-1 item and nit is fixed with tests. The
spec now settles the date on a change (Slice 1 → opening balance) and the admin counts.

1. **important — an emptied date on a change becomes today.** `services.py:198-199`,
   `schemas.py:27`, `admin.py:40-41, 55-58`, `test_finance_http.py:254-261`. PATCH
   `{"opened_on": null}` or clearing the date in the admin change form silently moves
   the wallet's start date to today; slice 2 computes balances from that date. Fix: on
   update `wallet.opened_on = check_opened_on(changes["opened_on"])` (null →
   `InvalidWalletDate`); `_opened_on_or_today` stays for create only; the admin change
   form makes the date required and its help text "Ngày tính số dư đầu." (the add form
   keeps "… Để trống: hôm nay."). Rewrite the two tests to expect the refusal (API 400,
   admin form error, date unchanged, no `SyncChange`).
2. **important (UX) — the currency filter lists all 155 currencies.** `admin.py:100`.
   Fix: `("currency", admin.RelatedOnlyFieldListFilter)`; an admin-client test that only
   the currencies of live wallets are offered.

Nits (once): `WalletAdmin.show_facets = admin.ShowFacets.NEVER` (spec: no counts);
`test_money.py:45-53` a 3-minor-unit `display_amount` case ("1 234.567");
`test_finance_http.py:332-338` name the child with the canary so the PUBLIC-mode
assertion can fail, and assert the redirect `Location` holds no name.
