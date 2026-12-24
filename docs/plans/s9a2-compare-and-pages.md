# S9a, job 2 — Comparing with now, and the pages

Goal: with the PIN, the owner opens a backup, sees what is gone or changed since, and reads one record then and now side by side. Reads only.
Spec: `docs/modules/sync.md` → "Looking into a backup (S9a" (every text is there, word for word) and Slice 5 → "What the page shows". Design:
`docs/plans/s9-old-version.md` → "Comparing", "Pages". Approved by the owner 2026-12-24. No migration, dependency, sync format or privacy rule changes.
Job 1 gives `services.own_backups`, `services.open_backup` (`OpenBackup.records`: records in the JSON form of `shared/plain_json.py`).

## Code (all under `backend/`)
1. **Comparison rows** move from `apps/sync/selectors.py` to new `apps/sync/comparison.py`: `_comparison_columns`, `_entry_target`, `_links`, `_text`,
   `_shown_value`, `_row_fields`, `_flat`, `_comparison_rows` and their small types, public names where both callers use them. Behaviour as now, but:
   - names come through a `Protocol` `LinkNames` (`name_of(column, value)`); `_ConflictLinks` stays with the conflicts and implements it;
   - `kind` is left out for `Entry` only: a relationship changed from "Bạn bè" to "Gia đình" shows on the conflict page too;
   - an amount reads as money. `apps/sync/hooks.py`: `register_amounts({(model label, field): path of link fields to the currency})`; `apps/finance/apps.py`
     registers `amount` (wallet → currency), `to_amount` (to_wallet → currency) and the wallet's `opening_balance` (currency). Text: `format_amount` plus the currency's code
     ("1500.00 USD", "45000 VND": the form a field accepts). A currency that cannot be found: the number as it is stored, then "(đơn vị nhỏ nhất)".
2. **Still PRIVATE?** `shared/privacy.py`: `still_private(request) -> bool`, False unless the middleware put its check on the request;
   `users/middleware.py` puts it there; `users/services.py`: `is_still_private(session, *, now)` loads the stored session by its key afresh,
   decides with `selectors.privacy_mode`, and when it is not PRIVATE sets `session.modified = False`, so that this request does not save its old session.
3. **Differences.** New `apps/sync/old_versions.py`, every function keyword-only `mode`, `services.NeedsPin` unless PRIVATE:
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
4. **Pages** in new `apps/sync/admin_old_versions.py` (views; `MachineAdmin.get_urls` lists them), names `sync_old` (`old/`), `sync_old_entry` (`old/entry/<uuid>/`), `sync_old_backup`
   (`old/<stamp>/`, GET, and POST with `q` and `page`), `sync_old_record` (`old/<stamp>/<entity>/<uuid>/`).
   - One decorator for all four: not PRIVATE → the PIN page with `next` = the path, before anything is read; run the view; render; `still_private` false → the PIN page, also in place of an error text and when the backup was still in memory.
   - Templates `sync/old_*.html` extending `admin/base_site.html`, fixed titles. An opening that fails renders the list of backups it came from (the entry's when the record is an entry that is here, else the
     general one) with the text in an `errornote`. An unknown record: 404.
   - The list: a form with "Tìm theo tên" (`autocomplete="off"`, placeholder), the paging as buttons of the same form, "Xem" in a new tab (Back to a page made by a POST would ask to send it again).
   - The record: line breaks kept (`white-space: pre-wrap`), rows that differ coloured **and** marked with a word for who cannot see the colour, links as in the spec.
   - `sensitive_variables()` on every function that holds records, names or rows, in `old_versions.py` too (the live side now runs in the app); `sensitive_post_parameters("q")`; no Django messages.
   - The link "Xem bản cũ" in `machine_change_list.html`; the button "Bản cũ" on every entry's change page: `EntryAdminMixin` gives `old_versions_url` to the page, `users/templates/admin/change_form.html` shows it.
5. **Left from job 1**: `LastOpened._use()` makes the timer inside its `try` too, so that nothing stays when that fails (test: a `Timer` whose constructor raises, a weak reference to what was opened is dead).
6. **Lists to extend**: import contracts (`sync.old_versions` and `sync.comparison` may use `sync.records`), `test_architecture.py`, `tests/canary/test_admin_canary.py` (below), `test_outbox_complete.py` if a service is exported.

## Tests first (synthetic data; `apps/sync/tests/` unless named)
- `test_comparison.py`: relationship kind; amounts in USD and VND, of a transfer between two currencies, of a wallet, on the conflict page and for a gone currency. The existing conflict tests stay green unchanged, but for those two.
- `test_old_versions.py`: gone, changed, in the trash, new here (not listed), equal; edited and edited back, a tag taken off and put on again, trashed twice, only a place moved: equal; two follow decisions of one day in the other order, tag groups in another order: changed; a
  gone story with pictures and credits is one line with counts; a credit deleted before its story, a ledger entry before its wallet: a line each; names of a credit, a ledger entry, a picture; a renamed story found by both names; a link to a record gone since; order of
  the lines; a tag deleted since; NSFW flags; an unknown kind and an unknown id: None; PUBLIC refused; the number of queries does not grow with the number of entries.
- `test_old_pages.py`: each text and state of the spec; paging and search by POST; the button on a story's page in both modes, the link on the sync page; no name in an address, a title, a log or Django's error report of a failed search; without the PIN each page, the search, an unknown backup and an unknown record answer
  alike, and the backup is never opened; with the PIN the canary name of an NSFW story shows (positive control).
- `apps/users/tests/`: `still_private` is false when nobody set it, after the lock button in another tab, after 10 minutes, and when the request is marked passive; then the answer is the PIN page (302, not 400), the old session is not saved again, and nothing of the page is sent.
- Canary: the four pages in `CUSTOM_PAGES`, with a real backup of the canary vault, hidden and unknown ids and a search for the canary.

Focused checks: `uv run pytest` on these files, all of `apps/sync/tests/test_conflicts.py`, `test_resolve.py`, `test_public_sync.py`, `backend/tests/test_architecture.py`, `backend/tests/test_owner_text.py`, `backend/tests/canary/test_admin_canary.py`;
`uv run python scripts/check.py --fast`. Measure once with 10 000 synthetic entries and report the seconds of the list.

## Done when
Every text and rule of the spec section has a test, and the gate passes.
