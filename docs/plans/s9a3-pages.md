# S9a, job 3 — The pages "Xem bản cũ"

Goal: with the PIN, the owner opens a backup, sees what is gone or changed since, and reads one record then and now side by side.
Spec: `docs/modules/sync.md` → "Looking into a backup (S9a" (every text is there, word for word) and Slice 5 → "What the page shows". Design:
`docs/plans/s9-old-version.md` → "Comparing", "Pages". Approved by the owner 2026-12-24. No migration, dependency, sync format or privacy rule changes.
Jobs 1 and 2 (done) give `services.own_backups`, `services.open_backup`, `sync/old_versions.py` (`differences`, `old_version`).

## Code (all under `backend/`)
1. **Still PRIVATE?** `shared/privacy.py`: `still_private(request) -> bool`, False unless the middleware put its check on the request;
   `users/middleware.py` puts it there; `users/services.py`: `is_still_private(session, *, now)` loads the stored session by its key afresh,
   decides with `selectors.privacy_mode`, and when it is not PRIVATE sets `session.modified = False`, so that this request does not save its old session.
2. **Pages** in new `apps/sync/admin_old_versions.py` (views; `MachineAdmin.get_urls` lists them), names `sync_old` (`old/`), `sync_old_entry` (`old/entry/<uuid>/`), `sync_old_backup`
   (`old/<stamp>/`, GET, and POST with `q` and `page`), `sync_old_record` (`old/<stamp>/<entity>/<uuid>/`).
   - One decorator for all four: not PRIVATE → the PIN page with `next` = the path, before anything is read; run the view; render; `still_private` false → the PIN page, also in place of an error text and when the backup was still in memory.
   - Templates `sync/old_*.html` extending `admin/base_site.html`, fixed titles. An opening that fails renders the list of backups it came from (the entry's when the record is an entry that is here, else the
     general one) with the text in an `errornote`. An unknown record: 404.
   - The list: a form with "Tìm theo tên" (`autocomplete="off"`, placeholder), the paging as buttons of the same form, "Xem" in a new tab (Back to a page made by a POST would ask to send it again).
   - The record: line breaks kept (`white-space: pre-wrap`), rows that differ coloured **and** marked with a word for who cannot see the colour, links as in the spec.
   - "Mở mục này" stands only when `is_open_here` and the record has a page that opens: its model (an entry: its module's) is registered in `admin.site` and that admin's `get_object(request, id)` finds it. A collection item, or the credit
     of a story in the trash, has none (test both).
   - `sensitive_variables()` on every function that holds records, names or rows; `sensitive_post_parameters("q")`; no Django messages.
   - The link "Xem bản cũ" in `machine_change_list.html`; the button "Bản cũ" on every entry's change page: `EntryAdminMixin` gives `old_versions_url` to the page, `users/templates/admin/change_form.html` shows it.
3. **Left from job 2**: `ConflictRow` in `sync/selectors.py` is only another name for `ComparisonRow`: use that one.
4. **Lists to extend**: `test_architecture.py`, `tests/canary/test_admin_canary.py` (below).

## Tests first (synthetic data; `apps/sync/tests/` unless named)
- `test_old_pages.py`: each text and state of the spec; paging and search by POST; the button on a story's page in both modes, the link on the sync page; no name in an address, a title, a log or Django's error report of a failed search; without the PIN each page, the search, an unknown backup and an unknown record answer
  alike, and the backup is never opened; with the PIN the canary name of an NSFW story shows (positive control).
- `apps/users/tests/`: `still_private` is false when nobody set it, after the lock button in another tab, after 10 minutes, and when the request is marked passive; then the answer is the PIN page (302, not 400), the old session is not saved again, and nothing of the page is sent.
- Canary: the four pages in `CUSTOM_PAGES`, with a real backup of the canary vault, hidden and unknown ids and a search for the canary.

Focused checks: `uv run pytest` on these files, `backend/tests/test_architecture.py`, `backend/tests/test_owner_text.py`, `backend/tests/canary/test_admin_canary.py`, `apps/users/tests`;
`uv run python scripts/check.py --fast`. Measure once with 10 000 synthetic entries and report the seconds of the list, the first time and the second.

## Done when
Every text and rule of the spec section has a test, and the gate passes.
