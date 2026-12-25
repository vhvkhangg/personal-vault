# Plan: nothing newer is deleted for good

**Goal**: in the admin, a ledger entry, category, credit, relationship, tag or tag group that changed after its delete page was made is not
deleted, alone or among several; the page shows what would go. Runs and follow decisions already do this one at a time.
Spec, read first: `docs/modules/vault.md` → A form opened before a change (the part "Deleting a record that has no trash"). Read also
`backend/apps/vault/admin_kit.py` (`StaleFormMixin`, `StaleDeleteMixin`, `record_token`) and `people/admin/decisions.py`, the example to follow.
No migration, no dependency, no change to services, API, sync or privacy rules.

## Code
- `vault/admin_kit.py`, `StaleDeleteMixin` (update its docstring: every admin of a record without a trash):
  - `actions = ("delete_selected",)` and a method `delete_selected(self, request, queryset)` with `@admin.action(permissions=["delete"],
    description=…)`, description as Django's own (its `gettext_lazy("Delete selected %(verbose_name_plural)s")`), so the menu text stays.
    A named method takes the place of the site's action (`ModelAdmin._get_base_actions`). It runs in one `transaction.atomic()`:
    1. rows, evaluated once and used for token, page and deletion: the given queryset for the first page; once confirmed (`post` sent),
       `self.get_queryset(request)` with the posted ids. The page posts to the list's address with its filters, and a record that no longer
       fits the filter (a ledger entry moved to another wallet) has changed, it is not gone;
    2. token = `record_token` over each row itself and its `stale_token_rows`, rows sorted by pk, so the list's order does not matter
       (the row too: a run or a decision has no rev, and its parent alone does not say which one the page showed). `delete_view` and
       `render_delete_form` use the same function with their one row;
    3. confirmed (`post` sent) and the token differs or is missing: nothing is deleted. No rows left → warning `BULK_GONE_MESSAGE`, back to the list
       (return None). Else warning `STALE_BULK_DELETE_MESSAGE` and the confirmation page again, with a new token;
    4. otherwise Django's `delete_selected(self, request, queryset)`. Its page is a `TemplateResponse`: add the token to `context_data`.
       To get its page in step 3, give the request a copy of `POST` without `post`.
  - The two messages as constants beside `STALE_DELETE_MESSAGE`, word for word from the spec.
  - `config/settings/base.py`: `DATA_UPLOAD_MAX_NUMBER_FIELDS` 1004 and its comment: this page posts one field more than Django's for 1,000 rows.
  - `delete_selected_confirmation_template = "vault/delete_selected_confirmation.html"` (new): extends Django's page; when something is refused
    (`perms_lacking`, `protected`) Django's block as it is; else "Xóa hẳn các mục này? Chúng không vào Thùng rác.", the lines (escaped), and Django's
    form with the hidden `pv_state`. The button texts are Django's.
- `finance/admin.py`
  - `LedgerEntryAdmin(StaleDeleteMixin, StaleFormMixin, …)`: its own `actions` and `delete_selected` go away. `get_deleted_objects` returns the
    spec's line, from `wallet_text`, `category_text`, `amount_text` and the date as `dd/mm/yyyy`; the `WalletClosed` refusal stays.
  - `CategoryAdmin(StaleDeleteMixin, …)`: `actions = None` stays; the line replaces `deleted`; the refusals stay.
- `people/admin/credits.py`, `people/admin/people.py` (`RelationshipAdmin`), `vault/admin.py` (`TagGroupAdmin`, `TagAdmin`): the mixin before `StaleFormMixin`,
  the spec's line in `get_deleted_objects`. `TagGroupAdmin.delete_view` and its refusal with the fixed reason stay.
  The relationship's "không còn liên lạc" only when contact ended.
  - `TagAdmin.get_queryset`: `select_related("group")`, so a tag and its group's name come from one read.
  - `TagAdmin.delete_queryset`: the tags no visible entry has first (`selectors.used_tags_or_groups`). A group the other machine renamed shows in PUBLIC
    mode only through a used tag; with that one deleted first, the others count as hidden and the service raises `TagNotFound` (a 500 today).
- `people/admin/decisions.py`: nothing to add for several at once: the mixin does it with `stale_token_rows` (the account).
- `vault/admin_runs.py`: `delete_selected` stays out of the menu; a forged POST still deletes nothing.
- A line is only text on the page: names never go to `str(obj)`, the history log, a URL or a title.
- `media/admin.py`: unchanged (the spec says why).

## Tests first
Helper `bulk_delete_token(client, url, ids)` in `backend/tests/helpers.py` beside `delete_token`: posts the action without `post` and reads `pv_state`.
Existing tests that delete on these pages now send a token from the page; no assertion of theirs is weakened.
- One page, for each of ledger entry, category, credit, relationship, tag, tag group: the page has the exact line, escaped (`<b>` in a name or note);
  an old token after a change through the service, and no token: nothing deleted, no outbox row, the change page opens with `STALE_DELETE_MESSAGE` and
  the new value; a fresh token deletes with one tombstone.
- Empty parts left out: an entry without a note, a transfer (no category; two wallets, two amounts), a credit without a character, a relationship in contact.
- Several, for each of ledger entry, credit, relationship, tag, tag group, follow decision: a fresh token deletes all; one changed → none deleted, no outbox row, the page
  again with the new value, `STALE_BULK_DELETE_MESSAGE` and a token that then works; no token → the same; one gone → none deleted, the others listed;
  all gone → the list with `BULK_GONE_MESSAGE`. A decision counts as changed when its account's rev changed.
- Hidden: a credit and a relationship of an NSFW work or person, and a decision of an NSFW account, whose delete page (one, several) was made with the PIN
  that then closed: status, target and text equal those for an unknown id (but for the posted id itself, which Django's text repeats), nothing deleted, no name on the page. Among several with a normal row: the same
  answer as when the hidden one is an id that does not exist.
- A record that became NSFW after the page was made without the PIN: not deleted, answered as missing.
- A list filtered by wallet: an entry moved to another wallet after the confirmation page counts as changed and is on the page that comes back.
- Two tags of one group renamed by the other machine (its name not from here), one on a normal entry and one on none: both deleted, without the PIN.
- 1,000 ledger entries confirmed at once are not refused with a 400 (`bulk_create` the rows in the test).
- Refusals keep their reason, one and several: group with tags, category with children or entries, closed wallet; nothing deleted. A refused page has no
  token, so take it first, then add the tag or the entry, or close the wallet (none of them changes the record itself), then confirm.
- The menu still reads "Xóa các giao dịch đã chọn"; runs and categories have no such action.
- `backend/tests/canary/test_admin_canary.py` passes unchanged.

## Checks to run
`uv run pytest backend/apps/vault backend/apps/finance backend/apps/people backend/tests/test_architecture.py backend/tests/test_owner_text.py`,
`uv run pytest -n auto backend/tests/canary/test_admin_canary.py`, then `uv run python scripts/check.py --fast`.

## Done when
Every rule, line and message of the spec part has a passing test and no existing test is weakened. A behaviour the spec leaves open: stop and report.
