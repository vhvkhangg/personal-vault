# Plan: gaps in money, privacy and small matches

**Goal**: the rest of what the review of the whole code found (2026-12-27) and what holds after a check. No model, migration, dependency, sync format or privacy rule changes. Each part is small and stands alone.
Spec, read first: `docs/modules/finance.md` (the opening balance; Transfer; monthly report → Admin; Possible duplicates → the delete), `docs/privacy.md` (Mode of a request; Media and thumbnails), `docs/modules/users.md` (the paragraph with `X-PV-Idle`),
`docs/modules/feed.md` ("One source per address", "A changed address"), `docs/modules/people.md` → Matching, `docs/modules/portability.md` (the fingerprint), `docs/modules/media.md` → Privacy notes. Texts word for word from there.

## Code (`backend/apps`)
**finance**
1. *Two copies of one expense, one deleted on each machine: both go.* `services.delete_ledger_entry` does what `delete_duplicate_entry` does today (partners get a new version); `delete_duplicate_entry` goes, its callers and docstring move over; the admin's `delete_model` loses its branch.
   Several at once in admin works row by row as today; a partner deleted a moment later in the same action ends as deleted on the other machine too.
2. *A VND → VND transfer whose source becomes a USD wallet keeps 1 000 000 as the amount received.* `services._checked_entry`: the received amount left unchanged, the wallets now of two currencies and the previous transfer within one currency → `TransferAmountNeeded`.
3. *A wallet that starts next month already counts as money today.* `check_opened_on(value, *, now)` refuses a day after today (`timezone.localdate(now)`) with `WalletDateAfterToday` ("Ngày bắt đầu không được sau hôm nay."), on create and when the date becomes another one: `update_wallet`, the admin field and `check_edited_wallet` (a mixed version, a wallet taken back from a backup) all compare with the stored date first. API 400. A received wallet is not checked.
4. *"Ăn uống" under VND opens the USD expenses too.* A list filter "Tiền tệ" on the ledger (`currency=<code>`, `LedgerCurrencyFilter` beside the wallet filter; choices: the currencies of the wallets this mode sees, "VND · Đồng Việt Nam"), by the currency of `wallet`; an unknown code shows nothing. Both category links of `report_categories.html` carry it.

**privacy (users, media, vault, portability)**
5. *The PIN page shows while the PIN still holds for up to a minute.* `admin/base_site.html`: `ping()` sends `X-PV-Idle` = whole seconds since `lastInput`. `middleware.py` passes `now − idle` to `services.touch`; the header counts only as 0–600 in ASCII digits, anything else is 0; `touch` never moves the time back.
6. *A private picture opened in its own tab stays after the PIN ends.* `media/api.py::_picture_response`: PRIVATE and `Sec-Fetch-Dest: document` → redirect to the picture's admin page, before any byte is read; a hidden or unknown id keeps its 404. No header, `image` and `empty` work as today; without the PIN nothing changes.
7. *Two entries with the same name and kind look alike in a box.* `vault/admin_kit.py`: `EntryChoiceField` says "Tên (NSFW)" and `EntryKindChoiceField` "Tên (Truyện, NSFW)" for an entry with the mark; every subclass keeps it. `collection/admin.py` loses its own copy of this. Without the PIN no such entry is in a box.
8. *An import preview shows the name of an entry marked NSFW while the preview was made.* `portability/selectors.py::preview_import`: a match that `dedup_primary_names` no longer returns is left out of the row (no fallback to the older name).
9. *A tag renamed and its name given to another tag between the preview and "Nhập".* Each importer puts the ids of the row's tags in `CheckedRow.references` (beside those it has), which `_fingerprint` already holds row by row.

**feed**
10. *A source taken back from the trash although its address was added again.* `vault/delete_guards.py` gains `register_restore` and `check_restore` (the same registry), asked by `restore_entry` before it writes; `feed` registers one that uses `check_source_url(..., excluding=itself)`. `POST /api/trash/{id}/restore` answers 400 with the text.
    "Bản cũ" → "Lấy lại" writes without `restore_entry`: `feed/sync_checks.check_edited_source` checks the address of a version that is not in the trash, unless the source is live here with that same address.
11. *After the address changed on the other machine, the old site's result still shows.* One selector `current_fetch_state(source) -> FetchState | None` (None when `fetched_url` is another address); the two admin columns, the three resolvers of `schemas.py` and `_validators` use it.

**people**
12. *Two YouTube videos count as one account.* `links.clean_link`: `CONTENT_QUERY_KEYS` beside `ACCOUNT_QUERY_KEYS`: `/watch` of `youtube.com` and of `facebook.com` keeps `v`, its value as pasted (`AbC` and `abc` are two videos). It fills neither handle nor id. Every other link as today.
13. *"@Đào" does not find "@đào".* `selectors/check.py`: handles and ids are compared in Python, both sides NFC and `casefold`, over the ids and the one field of the accounts in scope, as stored links are; no `iexact` left there. The database rule on ids stays as it is.

## Tests first
- 1: desktop and laptop each delete the other half from the ordinary page → conflicts, nothing lost (extend the test of the duplicates page); by the API; several at once; without a partner nothing else gets a new version. 2: refused with the received amount left as the form shows it (the key is not in the changes), saved with one; another USD wallet as the source of a USD → VND transfer keeps the VND amount.
- 3: today passes, tomorrow is refused on create and change, at 23:30 and 00:30 Vietnam time; a wallet that came with a future date: another field can change in the admin (the date posted unchanged) and by the API; a future date taken back from a backup is refused. Report tests with later dates get a later clock. 4: both links; two currencies; a transfer; an unknown code.
- 5: last key 50 s before the ping → PRIVATE ends 10 minutes after the key; bad, negative and huge values; never moved back; a click counts as now. 6: the header values above in both modes, and for a hidden id. 7: every box that offers entries, with and without the PIN.
- 8: the mark set between the matching and the names (monkeypatch) → neither name nor link; "Nhập" shows a new preview. 9: a note, a story and a film: the same names, another tag → `PreviewChanged`, nothing written; two rows whose two tags swapped names too. 10: taken back when the address is free, refused when used, from the trash and from "Bản cũ", with no record and no outbox row written; other kinds untouched. 11: admin and API.
- 12: two videos, one video twice, `profile.php?id=`, `v=AbC` and `v=abc`, `/channel/UC…` with and without a query (still one account). 13: handle and id, both directions, `Straße`/`STRASSE`; a hidden account gives only the fixed text.
- The canary scan covers the changed endpoints and the new filter; `test_owner_text.py` the new texts.

## Checks to run
The tests of `finance`, `users`, `media`, `collection`, `portability`, `feed` and `people`; in `vault/tests` those of the trash and the admin kit; `sync/tests/test_round_trip.py`; `backend/tests/test_architecture.py`, `test_owner_text.py`; the canary scan with `-k "media or ledger or feed or import or people or trash"`; the light `check.py` steps.

## Done when
Every numbered part has a test that failed before, no existing test is weakened, `makemigrations --check` finds nothing, nothing else changed. A behaviour the spec leaves open: stop and report.
