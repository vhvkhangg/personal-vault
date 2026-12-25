# Plan: wallet checks

**Goal**: the owner types a wallet's real balance on a date; the app keeps it, says whether it agrees with the ledger and shows the transactions that may explain a difference.
Spec, read first: `docs/modules/finance.md` → Wallet checks (all of it), Slice 2 → Visible entries, Possible duplicates → Admin. Read also `backend/apps/finance/`: `selectors.py`,
`duplicates.py` (the example of a read module), `services.py` from `check_opening_balance` to `update_wallet`, `admin.py` (`WalletAdmin`, `LedgerEntryAdmin`), `docs/adding-a-module.md` (a new synced record).
Approved by the owner (2026-12-25): the new synced record `WalletCheck` with its table, and the spec's decisions. No new dependency, no change to privacy rules or the bundle format, no change to existing data.

## Code
- `finance/models.py`: `WalletCheck` ("lần đối chiếu"; fields "ví", "ngày", "số dư thực tế"), the two range constraints, index (`wallet`, `checked_on`), `rev`, `__str__` = id. Migration `0008_wallet_check.py`: one `CreateModel`.
- `finance/selectors.py`: `wallet_check_rows(*, mode)` (`vault.visible_links`, `ends=("wallet",)`, `select_related("wallet__currency")`, ordered `-checked_on, -pk`) and
  `get_wallet_check(check_id, *, mode, wallet_id=None)` → `WalletCheckNotFound(vault.NotFoundError)`.
- `finance/checks.py` (new, read only, in the import contract beside `(reports) | (duplicates)`):
  - `CheckState` (StrEnum `matched`, `off`, `before_start`); frozen dataclasses `CheckResult` (`check`, `state`, `ledger_balance`, `difference`, the last two None when `before_start`), `Hint` (`entry`, `reason`), `CheckDetail`
    (`result`, `since: WalletCheck | None`, `later_match: WalletCheck | None`, `entries`, `entry_count`, `hints`, `more_hints: bool`, `entered_after: bool`).
  - One pure function compares: for one wallet, its opening balance, its checks and its moves (date, id, signed amount) sorted by date then id, with running sums and `bisect`. The moments compared: typed on its own day
    (`timezone.localdate(made_at(check.id)) == checked_on`): the sum after the day's entries with an id below the check's, and after each later one of that day; typed on another day: the end of the day only. It also gives the last moment that agreed. No loop over all entries per check.
  - Moves come from `selectors.ledger_rows(mode=mode)` with `values_list` of the needed columns, filtered to the wallets asked for. A transfer is −`amount` for `wallet` and +`to_amount` for `to_wallet`.
  - `wallet_checks(wallet_id, *, mode) -> list[CheckResult]`; `latest_results(wallet_ids, *, mode) -> dict[UUID, CheckResult]` (the newest that is not `before_start`; no ledger query when there are no checks);
    `check_detail(check_id, *, mode, wallet_id=None) -> CheckDetail`. "Newest", "before" and "after" always mean (`checked_on`, id). Each runs its queries in one `transaction.atomic(savepoint=False)`, as `duplicates` does: sync may write in between.
  - `ENTRY_LIMIT = 200`, `HINT_LIMIT = 20`. Full rows through `selectors.with_ledger_wallet_names`, loaded only for what is shown. The hints `extra` and `wrong_way` are found over the wallet's own moves in the range, not only the
    200; `other_wallet` by one query (dates of the range; the leg's wallet has the same currency; amount equal to |*d*| on the side its sign says; `wallet` and `to_wallet` both other than this one). Newest first over the three kinds together.
- `finance/duplicates.py`: `grouped_ids(*, mode) -> set[UUID]`, every id in a group. `LedgerEntryAdmin.duplicates_view` GET takes `?entry=<uuid>` and shows only that entry's group (`duplicate_group_for`, with the wallet names); a bad id or no group: the whole list.
- `finance/services.py`: `create_wallet_check`, `delete_wallet_check`, as the spec; `InvalidCheckDate`, `CheckBeforeWalletStart`; the balance through `check_opening_balance`; the wallet through `get_wallet`, no guard for a closed one.
  In `transaction.atomic`; when the newest check of that wallet and date has the same balance it is returned and nothing is written (100 → 90 → 100 makes three).
- `finance/displays.py`: the bodies of `LedgerEntryAdmin.wallet_text`, `category_text`, `amount_text` become functions here; the admin methods call them.
- `finance/admin_wallet_checks.py` (new; in the import contract beside `(admin_old_versions)`): the form (plain `forms.Form`, `autocomplete="off"` on the balance), the row views and a mixin for `WalletAdmin`:
  - URLs before the standard ones: `<uuid:wallet_id>/checks/` (`finance_wallet_checks`: GET, POST adds) and `<uuid:wallet_id>/checks/<uuid:check_id>/` (`finance_wallet_check`: GET, POST deletes), through `admin_view`. GET needs view or change permission on
    wallets, POST change; other methods 405; an unknown wallet or check: Django's 404. A refused form shows the same page with its errors on the fields; success redirects.
  - Column "Đối chiếu" (`check_link`): `get_changelist_instance` calls `super()`, then one `latest_results` for the rows of the page, set on them as `EntryAdminMixin` does for tags. On the change page a read-only field with the same link.
- `finance/admin.py`: `LedgerEntryAdmin` reads `?check=<uuid>` on add, change and delete: `get_changeform_initial_data` fills flow, wallet, amount and `occurred_on` when that check is `off` and its wallet open (nothing else from the check);
  the request's add form (`RequestLedgerForm`) refuses with the spec's text when `?check=` names a check that is `matched` now (the admin saves inside one transaction, so this is safe); a check that is `off` with `entered_after` fills in the wallet and date only;
  `response_post_save_add`, `response_post_save_change` and `response_delete` go back to the check. A bad or unknown id: as without it. Only an id is read, never an address.
- `finance/apps.py`: `register_amounts` for `("finance.walletcheck", "balance"): ("wallet", "currency")`. No `register_together` (nothing to mix). No edit check: reason in `NO_EDIT_CHECK` (never edited; any version is one somebody typed).
- `finance/api.py`, `schemas.py`: the four endpoints on `wallets_router`; amounts as decimal text.
- `finance/exports.py`: the column "Đối chiếu gần nhất", with `latest_results` once for all wallets.
- Template `finance/wallet_checks.html` in the manner of `ledger_duplicates.html` (breadcrumbs to the wallet, `scope` on headers, tables scroll sideways, texts escaped); one included table for hints and entries. Dates `25/12/2026`, amounts through `display_amount`.
- Lists that name everything: `RECORD_LABELS` ("Lần đối chiếu"), `SYNC_TABLE` and `_steps()` in `backend/tests/test_outbox_complete.py`, `backend/tests/test_architecture.py` (`checks.py` beside `duplicates.py`), `pyproject.toml` layers; `populate()` in `sync/tests/laptop.py`; in the canary `NEVER_HIDDEN` and `{public_wallet}` in a path (`scan.py`);
  `sync/tests/test_take_back.py` edits every kind of record and takes it back: a check is never edited, so give it its own case there (its version in a backup is unchanged; a deleted one can be looked at only) and do not weaken the others.

## Tests first (`finance/tests/test_wallet_checks.py`, `test_wallet_checks_http.py`)
- Agreement: typed on its own day: with the entries entered before it; after the first and after the second entered later; the second later one alone does not agree; a balance from before an entry already entered does not agree; typed on a later day: the end of the day only, an entry added to that day afterwards counts; around midnight in Vietnam's time; an entry of the day before entered later counts; both sides of a transfer; across currencies `to_amount`
  counts on the receiving side; negative; USD with cents; `opened_on` itself; `before_start` after `opened_on` moved; an entry of a trashed wallet (`receive_ledger_entry`) counts nowhere. Property test (hypothesis) against adding up by hand.
- An old result changes with an edit, a deletion, a new entry of an older date and a new opening balance; it comes back when that is undone. Nothing is written by reading.
- `since`: the newest earlier one that agrees, not one that is off, not a later one; two on one day (id decides); none. `entries` include the whole day of `since` and of the check, nothing after. `later_match`. With no `since`, an entry dated before `opened_on` (from the other machine) is listed. Agreed with later entries of the day: they are the `entries`; the walk-through of one missing Chi entered on both machines shows the second one there with "Có thể trùng".
- Hints: each of the three with both signs; a transfer out and in; half of an odd amount; one unit more or less; one day outside the range; another currency; an entry that names this wallet is never `other_wallet`; 21 → 20 and `more_hints`; a hint older than the 200 newest is found.
- Service: default today; in Vietnam's time (`NOW` of the factories); after today, before the start, bad balance, too large; the same twice is one row and one outbox row; 100 → 90 → 100 is three, the last one the newest; closed wallet; trashed and unknown wallet; delete. `WalletCheck` does not stop a wallet without entries from being trashed and purged.
- API: shape of each state, 201, 204, 400, 404, a check under another wallet's address, the same with and without the PIN.
- Pages: every text of the spec's table and when it is absent; walk-throughs 1 to 7; the form's errors; 201 entries; no "Xóa" for an entry in a duplicate group; a note with `<b>` escaped; the closed wallet has no "Ghi khoản còn thiếu"; no amount in any link.
- `?entry=` on the duplicates page: the 51st group; a bad id. The add form pressed twice, and after the missing entry arrived: refused, nothing written; without `?check=` as before; no amount filled in and no button when `entered_after`; a transfer's own text for `wrong_way`; the sign text only for a positive figure.
- The way back: add, change and delete with `?check=`; "save and add another" as before; a bad, unknown or deleted check id behaves as without it; prefilled for *d* > 0 and < 0, and not when it agrees.
- Wallet list: the three texts; `before_start` skipped. The number of queries of the list, the page and the export stays the same with 2 and with 20 wallets, checks and entries.
- Sync (`sync/tests/test_round_trip.py`, in its manner): a check made here before the other machine's entries arrive is off, then agrees; a check on each machine the same day: both are there, no conflict; the missing entry added on both: the check is off and the pair is in the
  possible duplicates; a wallet without entries purged there while a check was added here: a missing-link conflict there, a deleted-with-new one here; resolve once by keeping the wallet and once by taking the delete, and both machines end equal.
- `test_comparison.py` or `test_pick_fields.py` when they list every record; migration forward and back in `test_migrations.py`; canary: a check in the factory, probes for the four endpoints, both pages, the wallet list and the prefilled form.

## Checks to run
`uv run pytest backend/apps/finance backend/apps/sync/tests/test_round_trip.py backend/apps/sync/tests/test_pick_fields.py backend/apps/sync/tests/test_comparison.py backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_migrations.py backend/tests/test_outbox_complete.py`,
`uv run pytest -n auto backend/tests/canary -k "wallet or ledger"`, then `uv run python scripts/check.py --fast`.

## Done when
Every rule, text and walk-through of the spec part has a passing test and no existing test is weakened. A behaviour the spec leaves open: stop and report.
