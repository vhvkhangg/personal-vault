# S9a, job 2 — Comparing a backup with now

Goal: plain functions that say what is gone or changed since a backup, and show one record then and now, row by row. No page yet (job 3). Reads only.
Spec: `docs/modules/sync.md` → "Looking into a backup (S9a" (every text is there, word for word) and Slice 5 → "What the page shows". Design:
`docs/plans/s9-old-version.md` → "Comparing", "Pages". Approved by the owner 2026-12-24. No migration, dependency, sync format or privacy rule changes.
Job 1 (done) gives `services.open_backup` (`OpenBackup.records`: records in the JSON form of `shared/plain_json.py`).

## Code (all under `backend/`)
1. **Comparison rows** move from `apps/sync/selectors.py` to new `apps/sync/comparison.py`: `_comparison_columns`, `_entry_target`, `_links`, `_text`,
   `_shown_value`, `_row_fields`, `_flat`, `_comparison_rows` and their small types, public names where both callers use them. Behaviour as now, but:
   - names come through a `Protocol` `LinkNames` (`name_of(column, value)`); `_ConflictLinks` stays with the conflicts and implements it;
   - `kind` is left out for `Entry` only: a relationship changed from "Bạn bè" to "Gia đình" shows on the conflict page too;
   - an amount reads as money. `apps/sync/hooks.py`: `register_amounts({(model label, field): path of link fields to the currency})`; `apps/finance/apps.py`
     registers `amount` (wallet → currency), `to_amount` (to_wallet → currency) and the wallet's `opening_balance` (currency). Text: `format_amount` plus the currency's code
     ("1500.00 USD", "45000 VND": the form a field accepts). A currency that cannot be found: the number as it is stored, then "(đơn vị nhỏ nhất)".
2. **Differences.** New `apps/sync/old_versions.py`, every function keyword-only `mode`, `services.NeedsPin` unless PRIVATE:
   - `differences(opened, *, mode, search="") -> Differences`: the lines (entity, id, state, kind label, name) sorted as in the spec, and the three totals (of all, not of the search);
   - `old_version(opened, entity, entity_id, *, mode) -> OldVersion | None`: state, kind, name, rows, what is gone beside it by kind, whether the backup's
     has the NSFW mark and the present one has not, whether it is here and not in the trash. None: in neither, or `entity` is no synced record kind (looked up in `vault`'s list before any read).
   - The live side: `sync.records.every_record()` inside one `transaction.atomic()`, turned into the JSON form after it. `old_version` reads one record.
   - Content that decides "changed": the comparison columns of every row but `updated_at`, `_STORED_PLACES`, and `deleted_at` as "is set". Child rows without their id; sorted, unless the model's `Meta.ordering`
     names the id, then in id order.
   - Names: an entry's primary name (kind label from `vault.selectors.kind_label`), else `name`, `name_vi`, `code`, else the names of the entries it links joined by " – ", then its first date
     field as 18/12/2026; none of these: "—". A gone link: the backup's name + " (đã mất)". Search: `normalize_name` contained in any name of the entry in the backup or here; for other records in the shown name.
   - Gone beside another: a gone record with a CASCADE link (through `vault`, a small function exported by its selectors) to another gone one, unless a tombstone of its own is in the outbox
     (`vault.selectors.list_changes`) or in `sync.Tombstone`. Counted through every level.
   `sensitive_variables()` on every function that holds records, names or rows: the live side now runs in the app.
3. **Left from job 1**: `LastOpened._use()` makes the timer inside its `try` too, so that nothing stays when that fails (test: a `Timer` whose constructor raises, a weak reference to what was opened is dead).
4. **Lists to extend**: import contracts (`sync.old_versions` and `sync.comparison` may use `sync.records`), `test_architecture.py`, `test_outbox_complete.py` if a service is exported.

## Tests first (synthetic data; `apps/sync/tests/`)
- `test_comparison.py`: relationship kind; amounts in USD and VND, of a transfer between two currencies, of a wallet, on the conflict page and for a gone currency. The existing conflict tests stay green unchanged, but for those two.
- `test_old_versions.py`: gone, changed, in the trash, new here (not listed), equal; edited and edited back, a tag taken off and put on again, trashed twice, only a place moved: equal; two follow decisions of one day in the other order, tag groups in another order: changed; a
  gone story with pictures and credits is one line with counts; a credit deleted before its story, a ledger entry before its wallet: a line each; names of a credit, a ledger entry, a picture; a renamed story found by both names; a link to a record gone since; order of
  the lines; a tag deleted since; NSFW flags; an unknown kind and an unknown id: None; PUBLIC refused; the number of queries does not grow with the number of entries.

Focused checks: `uv run pytest` on these files, `test_conflicts.py`, `test_resolve.py`, `test_public_sync.py`, `test_open_backup.py`, `backend/tests/test_architecture.py`, `backend/tests/test_owner_text.py`;
`uv run python scripts/check.py --fast`. Measure once with 10 000 synthetic entries and report the seconds of `differences`.

## Done when
Every rule of the spec on what counts as gone or changed, on names and on rows has a test, the conflict page shows the two repairs, and the gate passes.
