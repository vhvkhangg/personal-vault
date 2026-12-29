# Plan: a page "Thùng rác" in the admin

**Goal**: the owner sees what is in the trash, restores it or deletes it for good, one by one or all at once. Until now only the API can.
Spec, read first: `docs/modules/vault.md` → Slice 6 — Trash (all of it; every text word for word from there); `docs/privacy.md` → Django admin.
Read also the page "Kiểm tra trùng" of accounts (`people/admin/accounts.py`, `check_view`) and "Đối chiếu ví" (`finance/admin/wallet_checks.py`) for how a page of its own is made, and `StaleFormMixin` / `StaleDeleteMixin` in `vault/admin_kit.py`.
Approved by the owner (2026-12-29): the page. No model, no migration, no change to the bundles, no new dependency.

## Code (`backend/apps/vault/`)
- `trash_kinds.py`: the registry. A kind offers, always with `mode`: its lines (id, what is shown, the word for "Loại", when it was trashed, a token of its state), one line by id, restore, delete for good, delete everything, and how many it has with a token over all of them (ids and revs). Entries are the first kind, built on the selectors and services that exist; `vault` registers it itself.
  `empty_trash` of the service stays the one way to empty entries; the page needs to know how many it refused, the API still tells no number.
- `admin_trash.py`: the list, the two questions and the four actions, wired as other pages of their own are, with a link on the admin's home for a logged-in owner. Reads through selectors with `request_mode(request)`, writes through services only.
  Ids and tokens go in POST bodies; the address holds at most the kind and the page number; `<title>` is "Thùng rác". Names are escaped. Every POST has CSRF and the mode the page was made in; a page made with the PIN and sent without it is answered as the other admin pages do.
  The question "Dọn thùng rác" carries the token of everything it counted; checked again in the transaction that deletes, all or nothing over the kinds.
- Sorting lines of several kinds on one page must not read them all: each kind gives at most the lines up to the end of the asked page, merged by time then id.

## Tests first (`vault/tests/test_trash_page.py`)
- Walk-throughs 1 to 3, texts word for word; "Quay lại" and a GET of an action change nothing; the empty page.
- Order, 100 a page with 101 lines, the choice "Loại" (only kinds that are there; an unknown one shows nothing), two entries trashed in the same moment.
- A line restored, deleted or changed in another tab: the text, nothing written. A `delete_guards` refusal, for restoring and for deleting: its own text, the line stays; in "Dọn thùng rác" the others go and the message names the number left. An entry without a name reads as elsewhere in the admin.
- "Dọn thùng rác": the number in the question; an entry trashed, restored or changed since: the text, nothing deleted; all pages go; no button (and a forged POST is refused) with a kind chosen; an NSFW entry trashed meanwhile, without the PIN, changes nothing of the answer.
- Privacy: an NSFW entry in the trash is listed only with the PIN; without it no name, count, page number or text gives it away, and emptying keeps it; its id in each action answers as an unknown id; a page made with the PIN sent after it ended.
- Outbox: one stamp for a restore, one tombstone per entry deleted. A name with `<b>` is escaped. Not logged in: the login page.
- A second kind registered only in the test: merged in order, restored, deleted, emptied; a kind that has nothing.
- The canary admin scan gets the page, the questions and every action; `test_owner_text.py`, `test_architecture.py`, `test_outbox_complete.py` follow. The API tests of the trash stay as they are.

## Checks to run
The tests of `vault`; in `backend/tests`: the three named above and `test_outbox.py`; the canary scan with `-k "trash or admin"`; the light `check.py` steps.

## Done when
Every rule and text of the page has a passing test. A behaviour the spec leaves open: stop and report.
