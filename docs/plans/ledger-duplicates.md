# Plan: possible duplicate transactions

**Goal**: a page in the admin that lists transactions possibly entered twice; the owner deletes one or marks the group "Không trùng".
Spec, read first: `docs/modules/finance.md` → Possible duplicates (all of it) and Slice 2 → Visible entries. Read also
`backend/apps/finance/` (`services.py` from `LEDGER_FIELDS` and `_checked_entry` on, `admin.py` from `LedgerForm` on, `reports.py` as the example of a read
module with its own admin page) and `backend/apps/vault/admin_kit.py` (`record_token`, `StaleDeleteMixin`).
Approved by the owner (2026-12-25): the mark as a new column, 3 days, transfers included, no warning on saving. No new dependency, no change to privacy rules or
to the sync format.

## Code
- `finance/models.py`: `LedgerEntry.not_duplicate = BooleanField("không trùng", default=False, help_text=<spec>)`; migration `0007_…`: one `AddField`.
- `finance/duplicates.py` (new, read only, like `reports.py`):
  - `NEAR_DAYS = 3`; a pure function that takes plain rows (id, flow, wallet, to_wallet, amount, to_amount, date, mark) and returns the groups as lists of ids, in
    the spec's order. Put each row under its legs, (wallet, out, amount) and (wallet, in, amount); inside a leg sorted by date compare a row only with those at
    most `NEAR_DAYS` before it; join the pairs into groups. No comparison of every row with every row.
  - `count_duplicate_groups(*, mode) -> int` and `duplicate_groups(*, mode, limit=None) -> DuplicateList` (frozen dataclass: `total`, `groups` as tuples of
    `LedgerEntry`). Both read `selectors.ledger_rows(mode=mode)` with `values_list` of those columns only (the ledger list shows the count on every view, and a ledger
    holds tens of thousands of rows); full rows, through `selectors.with_ledger_wallet_names`, are loaded in one query for the groups returned only. Both queries of one call run in one `transaction.atomic()`, as in `reports.monthly_report`: the background sync may write in between.
  - `pyproject.toml`: in the import contract's layers `(reports)` becomes `(reports) | (duplicates)`; the architecture test about `reports.py` covers this module too.
- `finance/services.py`:
  - `mark_not_duplicates(entry_ids, *, mode)`: `transaction.atomic`; every id through `selectors.get_ledger_entry` before the first write; `save_record(entry,
    fields=("not_duplicate",))` for those without the mark; an id twice in the list is one.
  - `update_ledger_entry` and `check_ledger_entry` take the key `not_duplicate` beside `LEDGER_FIELDS` (which stays as it is: a new entry has no mark). Not a `bool` → `InvalidLedgerValue`.
    After the merge: when flow, wallet, amount, to_wallet, to_amount or occurred_on has another value than the stored row, the mark becomes false, whatever was sent;
    save the column only when its value changes or was sent. `WalletClosed` applies to this key as to the others.
- `finance/apps.py`: `finance.ledgerentry.not_duplicate` goes at the end of the ledger's group in `register_together`.
- `finance/api.py`, `schemas.py`: `GET /ledger/duplicates`, `POST /ledger/not-duplicates` (body `{entries: list[UUID]}`, 1 to 1,000, extra keys forbidden) → 204, both
  above the `/{entry_id}` routes; `LedgerOut.not_duplicate`, `LedgerPatch.not_duplicate` (`StrictBool`: pydantic would turn 1 and "yes" into true before the service sees them; null reaches the service, which refuses it).
- `shared/ids.py`: `made_at(value: UUID) -> datetime | None`: the moment inside a UUIDv7 (`UUID.time` is milliseconds since 1970 for version 7), aware, UTC; None for another version.
- `finance/admin.py`, `LedgerEntryAdmin`:
  - `duplicates_view` at `duplicates/`, name `finance_ledger_duplicates`; other methods 405; GET needs the view, POST the change permission.
  - GET: `duplicate_groups(limit=50)`; a row's texts come from the existing `wallet_text`, `category_text`, `amount_text`; "—" when `made_at` is None.
  - POST: one hidden field `entries` (ids joined by commas) and `pv_state` = `record_token` over the group's rows sorted by pk. In one `transaction.atomic()`: read the rows by those ids through
    `get_queryset`; a bad id, a missing row, a missing or other token → the "changed meanwhile" warning, nothing written; else `mark_not_duplicates` and the "marked" message. Both
    redirect to the page (a reload never posts again).
  - "Xóa" links to the delete page with `?from=duplicates`; `response_delete` then returns to this page (only that fixed word is read, never an address). "Sửa" links to the change page.
  - `changelist_view` passes the count to `ledger_change_list.html`: the button left of "Báo cáo tháng".
  - `LedgerForm` gets a tick box `not_duplicate`, shown only for an entry that has the mark: `LedgerEntryAdmin.get_fields()` adds it, not the form's `__init__`, or Django does not draw it; `rate_text` and `pv_state` stay. `values()` sends it only when changed.
- Lists that name everything, to extend: `record_token` in the allowed imports of `backend/tests/test_architecture.py`; `mark_not_duplicates` in `_steps()` of `backend/tests/test_outbox_complete.py`, before the
  ledger entry is deleted; the ledger's group in `sync/tests/test_comparison.py`; `not_duplicate: false` in the whole-answer comparison of `finance/tests/test_ledger_http.py`.
- Template `finance/ledger_duplicates.html`, in the manner of `ledger_report.html`: breadcrumbs, the text, one `<section>` per group with a table (`scope` on its headers) in a
  wrapper that scrolls sideways on a phone, notes escaped. All texts word for word from the spec.

## Tests first (`finance/tests/test_duplicates.py`, `test_duplicates_http.py`; `shared` tests for `made_at`)
- Pair rule, one case each: same day, 3 days apart (listed), 4 days (not); another wallet, amount; Chi with Thu (not); transfer twice; transfers to two wallets (not); a transfer with a Chi
  from its wallet, with a Thu into its other wallet; a transfer A → B and one B → A (not); across currencies with the same amount sent and another received (listed);
  the same number in wallets of two currencies (not).
- Groups: five days in a row are one group; a transfer with a Chi on one side and a Thu on the other is one; order of groups and rows; a property test (hypothesis): the groups equal those from comparing every pair.
- Mark: hides the group; the walk-through with the coffee of 26/12 lists exactly 26, 25, 24 and 23; one marked and one not are listed.
- Mark cleared by each of type, wallet, other wallet, amount, received amount, date, also when the same change sends `not_duplicate: true`; kept by a note, a category, the same value sent again; a
  value that is not a bool or is null refused.
- `mark_not_duplicates`: one outbox row for each newly marked entry, none for one already marked; an unknown id marks nothing; works in a closed wallet; unticking in a closed wallet gives `WalletClosed`.
- An entry whose wallet is in the trash (`_received_trashed_wallet_ledger` in the canary factory shows how) is neither listed nor counted, and its id is a 404.
- API: shape, 204, 404, bad body, the same with and without the PIN; PATCH unticks.
- Page: walk-throughs 1, 2 and 4; every text and column; "(cùng ngày)" only where another row of the group has that date; "Nhập lúc" in Vietnam time; a note with `<b>` escaped; the empty text; 51 groups
  → 50 shown and "Đang hiện 50 nhóm mới nhất trong 51 nhóm."; the button with and without a number.
- Page, "Không trùng": marks and says so; an entry changed or deleted meanwhile, no token, a token of another group, bad ids: nothing marked, no outbox row, the warning; a third entry that joined
  meanwhile does not stop it, and the group stays listed.
- Delete from the page: comes back to it; from the ledger list: to the list as before; `?from=` with any other value: to the list; changed meanwhile: as today.
- Change form: the box shown only with the mark; unticking lists the group again; the add form has none.
- The number of queries of the page and of the ledger list stays the same with 5 and with 50 groups.
- Sync: the mark travels to the other machine (`sync/tests/test_round_trip.py`); choosing the other machine's amount in a conflict takes its mark along (`test_pick_fields.py`).
- Canary: probes for both endpoints in `backend/tests/canary/probes.py`, the page in `test_admin_canary.py`; the factory gets one more Chi of 45 000 from the cash wallet (a plain synthetic note, as its others: finance is never NSFW), and a check that the group and the button's number are really there. Migration forward and back in `test_migrations.py` as its others.

## Checks to run
`uv run pytest backend/apps/finance backend/shared backend/apps/sync/tests/test_round_trip.py backend/apps/sync/tests/test_pick_fields.py backend/apps/sync/tests/test_comparison.py backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_migrations.py backend/tests/test_outbox_complete.py`,
`uv run pytest -n auto backend/tests/canary -k ledger`, then `uv run python scripts/check.py --fast`.

## Done when
Every rule, text and walk-through of the spec part has a passing test and no existing test is weakened. A behaviour the spec leaves open: stop and report.
