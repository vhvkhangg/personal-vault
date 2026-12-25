# Choosing per field in a conflict

**Goal.** On the page of a conflict where both machines have the record, the owner picks a side per field; every field has a side already, and one button saves. The two buttons for the whole record stay as they are.
The second plan (`take-back.md`) uses the same rows, the same mixing and the same module rules: build them for both, but nothing that only that plan needs.

**Read:** `docs/modules/sync.md` → "Slice 5" up to "Choosing per field" (whole), "An NSFW mark does not wait", "Pages without the PIN"; `.claude/rules/*.md`. Code: `sync/comparison.py`, `sync/hooks.py`,
`sync/selectors.py` (`conflict_detail`), `sync/services/resolve.py`, `sync/admin.py` (`ConflictAdmin`), `vault/replica.py` (`prepare_received`, `write_received`, `write_chosen`, `without_links`), `vault/record_checks.py`.

## Change
- **`sync/hooks.py`**: `register_together(*groups: tuple[str, ...])` and `group_of(field) -> tuple[str, ...] | None`; a field is `"<model label>.<attname>"`. Registered in each module's `AppConfig.ready`, exactly the table of the spec:
  people (person, account, credit), location, finance (wallet, ledger entry), feed (article). A field is in one group at most: a second registration raises.
- **`sync/comparison.py`**: `ComparisonRow` gains `choice: str` (the first member of the group, or the row's own key; `""` for a row that is equal or never asked) and `follows: str` (the name of the row that has the buttons; `""` for that one).
  `comparison_rows` takes `never_asked: Collection[str]` and puts the differing rows of one choice together, at the place of the first. `choices_of(rows) -> frozenset[str]`.
  Which lists have an order that counts, and their sorting, move here from `old_versions.py` (`_order_that_counts`, `_in_own_order`); the conflict page uses them too, so two decisions of one day in another order differ.
  `with_fields_of(base, other, choices) -> Record`: a deep copy of `base` with those choices taken from `other`: a column in its own table, a child list whole, `normalized` with the `name` beside it. A column that `other` lacks stays; a child list that `other` lacks is an empty list (`vault.internal` leaves empty ones out).
- **`vault/record_checks.py`**: `register_edit(model, check)` and `check_edit(edit)`; `Edit` (frozen): `row` (the record's or the module's row as it would be, an entry's own fields filled in as `write_received` does), `children`, `mode`, `now`. A check raises the
  `VaultError` of its service and changes nothing. An entry runs the check of `Entry` and that of its module.
  `vault/replica.py`: `check_edited(prepared, *, mode, now)` calls it; the piece of `write_received` that fills in the entry's fields is shared, not copied.
- **Checks**, each comparing with the record here now and calling the function its service uses: `Entry` (when its tags differ from now: at most one of a single-choice group; split that part out of `check_tag_choice`), `TagGroup`
  (`GroupHasMultiTagEntries` when the mark comes on), `Wallet` (`check_wallet_entry_guards`), `LedgerEntry` (`check_ledger_entry` with
  `entry_id`, or moving an entry out of a closed wallet passes; amounts as text through `format_amount` with the decimals of the wallets chosen), `Category` (`check_category_parent`), `feed.Source` (`check_source_url`).
- **`sync/services/resolve.py`**: `resolve_by_field(conflict_id, *, mode, seen, picks: Mapping[str, Side], now)`; `Side` is `StrEnum` `here` / `there`. Inside the transaction: `_open`; the choices worked out again from the two records there
  (not from the form) must equal `picks.keys()`, and both records must exist, else `ConflictStale`. None `there`: what `keep_here` does; all `there`: what `take_there` does; else base = the incoming record, the choices picked `here` put in,
  `updated_at` = `now` for an entry, `prepare_received`, links as in `_write_there`, `check_edited`, `write_chosen`, then the same end as `take_there` (`_finish`, `record_applied_change`, `retry_held`). Split the bodies of the two functions so that nothing is
  copied and no transaction is opened twice. When the mark of the result is not the one here, the
  hooks of `vault.mark_hooks` run before the write, through a small service of `vault` shared with `set_nsfw_with_notes`; `resolve_by_field` returns their notes for the message. `collection.services.check_new_mark` must
  count the items of a collection that is itself in the trash as well (`items_in_order` calls it empty, and the hook would then delete them). A `VaultError` of a check or a hook becomes `FieldsRefused(ResolveError)` whose `public_message` is "Chưa lưu được: " + its text.
- **`sync/models.py`**: `ConflictClosed.CHOSEN_BY_FIELD` "chọn từng trường"; a choices-only migration.
- **`sync/selectors.py`**: `ConflictDetail` gains `can_pick` (open, both records there, something to choose) and `preselected_there: frozenset[str]` (`vault.entry.nsfw` when only the other version has the mark, else empty).
  Never asked on this page: `vault.entry.updated_at`.
- **`sync/admin.py`**, template: POST `<uuid>/fields/` (`sync_conflict_fields`), fields `pick-<choice>`; the round buttons belong to the form through the `form=` attribute, since the table stands inside admin's own form; each has a
  `<label>` with the value's text. After a refusal that is no `ConflictStale`: a redirect to the page with `?picked=1&there=<choice>&there=…`; with `picked` the page takes the sides from it (unknown names ignored), else the first ones.
  The error report hides both versions, as now. The table with the round buttons is a partial (`sync/_rows.html`) with the two column titles as parameters.
- Guards to extend: `test_architecture.py` (public names of `sync.hooks`, `vault.record_checks`, `vault.replica`), `test_outbox_complete.py` (`resolve_by_field` in `SYNC_TESTED_ELSEWHERE`), the canary's `ELSEWHERE` (`sync_conflict_fields`).

## Tests first (one line per rule)
1. Rows: a differing row has a choice; equal rows and `updated_at` have none; the rows of one group stand together, share the choice, and all but the first name the first; a group that is equal has none.
2. `with_fields_of`: a list empty on one side, both ways; an entry's own column, a module's column, a child list, a name with its `normalized`; `base` and `other` are not changed; nothing else differs from `base`.
3. Every group of the spec's table: a pick takes all its members (one test over the registry), and nothing outside the table is grouped.
   Two follow decisions of one day in another order: a row that differs, and picking a note alone does not change the current decision.
4. Architecture: every `CheckConstraint` of a synced model that is no child row and names two or more columns lies inside one group, or is listed with a reason (`people_relationship_ordered_pair`: the two people never change).
5. Architecture: every synced record model and module model has an edit check or a reason in one table of the test (as `NOT_WRITES` has).
6. The spec's walk-through on two machines (`laptop.py`): the mixed story here; one outbox change based on the incoming rev; the laptop applies it and closes its own conflict; `updated_at` is `now`; `closed_how`.
7. None `there` gives exactly `keep_here`'s result, all `there` exactly `take_there`'s (rev base, `updated_at`, the stored version this app cannot read can still be kept).
8. NSFW: chosen already "Có" whichever machine has it, both ways round; the owner can pick "Không"; the picture of a story that ends NSFW does not show in PUBLIC; the search and the AI's index follow the result. A changed mark takes a story out of the collections of the
   other kind (with their outbox changes and the note) and is refused for a collection with items, also one in the trash here that the other machine has live, with its items still there; an unchanged one asks nothing.
9. Each check of the list, through `resolve_by_field`, with its own text: a mixed version refused and nothing written (records, outbox, conflict, index); the ledger entry whose date comes from here and wallet from there, and one that
   is in a closed wallet here.
10. A link not here, a link deleted here (a tag dropped, a holder emptied), a clash: as `take_there`.
11. Stale: a rev or the mark changed; a choice missing, one too many, an unknown side; a closed conflict; one side absent. Nothing written.
12. The page: what is chosen already; the texts; `(chọn cùng “…”)`; no "Lưu lựa chọn" when only `updated_at` differs, with its sentence; none for a one-sided or closed conflict; the choices kept after a refusal, not after a stale page.
13. Without the PIN: a normal conflict can be settled by field; one that touches an NSFW entry is 404 on `fields/` for each rule of "Pages without the PIN"; a refusal says the same whether a hidden entry exists or not (`TagGroup`).
14. No value in the address, the message or a log.

**Checks:** pytest `-n auto -q` on `backend/apps/sync backend/apps/vault backend/apps/finance backend/apps/feed backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_outbox_complete.py backend/tests/test_migrations.py`,
the canary with `-k "sync or conflict or admin"`, then the static steps of `scripts/check.py`.
**Approved:** the design (owner, 2026-12-24). No new dependency, no change of the sync format, no data migration.
**Real situations behind the parts:** both machines edit one record in the same days (ordinary); fields mixed that make a wrong sum or address (one click); a rule across records (a wallet closed on one machine).
**Done when** the tests pass and `keep/`, `take/` and their tests are unchanged but for moved code.
