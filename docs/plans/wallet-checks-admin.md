# Plan: wallet checks, admin and export

**Goal**: the owner checks a wallet in the admin: a column in the wallet list, a page with the form, the result, the hints and the transactions, a prefilled "Ghi khoản còn thiếu", and the way back after a fix.
The core is on `main`: `finance/checks.py`, `create_wallet_check`, `delete_wallet_check`, the API.
Spec, read first: `docs/modules/finance.md` → Wallet checks (all of it; every text word for word from its table), Possible duplicates → Admin. Read also `finance/checks.py`, `duplicates.py`, `admin.py` (`WalletAdmin`, `LedgerForm`,
`LedgerEntryAdmin`), `exports.py`, `displays.py`, `EntryAdminMixin` in `vault/admin_kit.py`, `templates/finance/ledger_duplicates.html`.
Approved by the owner (2026-12-25): the spec. No model change, no migration, no new dependency.

## Code
- `finance/duplicates.py`: `grouped_ids(*, mode) -> set[UUID]`, every id in a group. `LedgerEntryAdmin.duplicates_view` GET takes `?entry=<uuid>` and shows only that entry's group (`duplicate_group_for`, with the wallet names); a bad id or no group: the whole list.
- `finance/displays.py`: the bodies of `LedgerEntryAdmin.wallet_text`, `category_text`, `amount_text` become functions here; the admin methods call them.
- `finance/admin_wallet_checks.py` (new; in the import contract beside `(admin_old_versions)`): the form (plain `forms.Form`, `autocomplete="off"` on the balance), the row views and a mixin for `WalletAdmin`:
  - URLs before the standard ones: `<uuid:wallet_id>/checks/` (`finance_wallet_checks`: GET, POST adds) and `<uuid:wallet_id>/checks/<uuid:check_id>/` (`finance_wallet_check`: GET, POST deletes), through `admin_view`. GET needs view or change permission on
    wallets, POST change; other methods 405; an unknown wallet or check: Django's 404. A refused form shows the same page with its errors on the fields; success redirects.
  - Column "Đối chiếu" (`check_link`): `get_changelist_instance` calls `super()`, then one `latest_results` for the rows of the page, set on them as `EntryAdminMixin` does for tags. On the change page a read-only field with the same link.
- `finance/admin.py`: `LedgerEntryAdmin` reads `?check=<uuid>` on add, change and delete: `get_changeform_initial_data` fills flow, wallet, amount and `occurred_on` when that check is `off` and its wallet open (nothing else from the check);
  the request's add form (`RequestLedgerForm`) refuses with the spec's text when `?check=` names a check that is `matched` now (the admin saves inside one transaction, so this is safe); a check that is `off` with `entered_after` fills in the wallet and date only;
  `response_post_save_add`, `response_post_save_change` and `response_delete` go back to the check. A bad or unknown id: as without it. Only an id is read, never an address.
- `finance/exports.py`: the column "Đối chiếu gần nhất", with `latest_results` once for all wallets.
- Template `finance/wallet_checks.html` in the manner of `ledger_duplicates.html` (breadcrumbs to the wallet, `scope` on headers, tables scroll sideways, texts escaped); one included table for hints and entries. Dates `25/12/2026`, amounts through `display_amount`.
- Lists that name everything: `pyproject.toml` layers; `backend/tests/canary/test_admin_canary.py` (`CUSTOM_PAGES`).

## Tests first (`finance/tests/test_wallet_checks_http.py`)
- Pages: every text of the spec's table and when it is absent; walk-throughs 1 to 7; the form's errors; 201 entries; no "Xóa" for an entry in a duplicate group; a note with `<b>` escaped; the closed wallet has no "Ghi khoản còn thiếu"; no amount in any link.
- `?entry=` on the duplicates page: the 51st group; a bad id. The add form pressed twice, and after the missing entry arrived: refused, nothing written; without `?check=` as before; no amount filled in and no button when `entered_after`; a transfer's own text for `wrong_way`; the sign text only for a positive figure.
- The way back: add, change and delete with `?check=`; "save and add another" as before; a bad, unknown or deleted check id behaves as without it; prefilled for *d* > 0 and < 0, and not when it agrees.
- Wallet list: the three texts; `before_start` skipped. The number of queries of the list, the page and the export stays the same with 2 and with 20 wallets, checks and entries.
- Canary: both pages, the wallet list, the prefilled form.
- `test_wallet_checks.py`, `test_create_wallet_check_defaults_to_today_in_vietnam_time_and_records_every_call`: it takes "today" from the real clock and can fail around midnight; fixed moments with `uuid7_at` instead.

## Checks to run
`uv run pytest backend/apps/finance backend/tests/test_architecture.py backend/tests/test_owner_text.py`, `uv run pytest -n auto backend/tests/canary -k "wallet or ledger or finance"`, then `uv run python scripts/check.py --fast`.

## Done when
Every text, page rule and walk-through of the spec part has a passing test and no existing test is weakened. A behaviour the spec leaves open: stop and report.
