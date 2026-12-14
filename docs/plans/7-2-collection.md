# Plan 7.2 — Collections (`collection`)

Spec: [modules/collection.md](../modules/collection.md). Every rule, label, text and
walk-through is there; copy the texts exactly. New module recipe:
[adding-a-module.md](../adding-a-module.md); templates: `apps/knowledge` (an `Entry`
with title, tags, Yêu thích in admin) and `apps/people` credits (a link row with ranks:
`services/credits.py`, `selectors/credits.py`, `admin/credits.py`).

## Goal
The owner builds ordered collections of any entries in admin (Bộ sưu tập), with a note
per item, and reads and edits them through `/api/collections`; in PUBLIC mode a hidden
collection is absent and a hidden item leaves no name, count or number gap.

## Approved ask-first items (owner, 2026-12-13)
- The new app label `collection` (brief §6.1, permanent, ADR-0001).
- Nothing else: no dependency, privacy-rule, sync-format or data migration. If the work
  seems to need one, stop and report.

## Settled with this plan
- App `apps/collection`: `apps.py` (verbose name "Bộ sưu tập"; `ready()` registers the
  kind `public_by_default=True`, the search source, the exporter, as `knowledge/apps.py`),
  `models.py`, `services.py`, `selectors.py`, `search_sources.py`, `exports.py`,
  `schemas.py`, `api.py`, `admin.py`, `migrations/0001_initial.py`, `tests/`
  (`factories.py`, `test_collections.py`, `test_items.py`, `test_order.py`,
  `test_collections_http.py`, `test_collections_admin.py`).
- `shared/text.py`: `clean_multiline(text: str) -> str` (NFC, `\r\n` and `\r` → `\n`,
  `strip()`), moved out of `knowledge.services.clean_body`, which now calls it (DRY: the
  same rule for a note body, a description and an item note). Knowledge tests stay green
  untouched.
- `Collection(Entry)`: `entry_ptr` with `related_name="+"` as `Note`; `description =
  TextField("mô tả", blank=True)`; `DESCRIPTION_MAX = 2_000`. `CollectionItem`: fields
  as the spec, `note = TextField("ghi chú", blank=True)`, `ITEM_NOTE_MAX = 1_000`,
  `position = PositiveBigIntegerField("thứ tự")` (amended in review), `rev` as `Credit`;
  `UniqueConstraint(collection, entry)` with `violation_error_message =
  DUPLICATE_ITEM_MESSAGE` (one constant, shared with `DuplicateCollectionItem`);
  `related_name="+"` on both FKs; Meta labels from the spec.
- Exceptions (all `VaultError`, spec texts): `InvalidCollection`, `InvalidItemNote`,
  `InvalidItemPosition`, `InvalidCollectionItem`, `NestedCollection`,
  `DuplicateCollectionItem`, `CollectionOrderNeedsPrivateMode`, `ItemsChanged`; not found
  → `vault.EntryNotFound` for a collection, `CollectionItemNotFound(NotFoundError)` for
  an item (404 through the existing handler).
- Services as the spec. Ranks, `next_position`, `_move` and the "resend writes nothing"
  rule copy the credit ones (`people/services/credits.py` `_rank`, `_move`,
  `add_credit`, `update_credit`), with `ends=("collection", "entry")`; a rank past the
  last means last in both modes (credits refuse it in PUBLIC mode; here it is not a
  move). Item writes through `vault.insert_record`, `save_record`, `delete_record`;
  `add_item` catches the unique violation in a savepoint as `_one_per_role`.
- `order_by_typed_numbers(rows: Sequence[TypedRow]) -> list[Hashable]` with
  `TypedRow(key, typed: int | None, old_rank: int | None)` (a frozen dataclass): sort key
  `(typed is None, typed or 0, not new_number, old_rank is None, old_rank or 0,
  input index)`, where `new_number = old_rank is None or typed != old_rank`. Pure, no ORM.
- Selectors: `list_collections` with `item_count` as a `Subquery` count over
  `visible_links(CollectionItem…, ends=("collection", "entry"))` (one query, no N+1);
  `list_items` returns `ItemView(id, rank, note, entry: EntryRef(id, name, kind,
  kind_label))`; `kind_label` = `django.apps.apps.get_model(kind)._meta.verbose_name`
  with its first letter capitalised, "Mục" for an unknown kind (no import of other
  apps); `addable_entries(*, mode)` = `entry_rows(Entry.objects.exclude(kind=
  "collection.collection"), mode=mode)` sorted in Python by `vietnamese_sort_key` of
  the primary name.
- Search source: the description only. Export module key `collections`, title "Bộ sưu
  tập", columns and item line as the spec, rows from `list_collections` and
  `list_items` in the export's mode; `private` = the collection's sensitivity is not
  PUBLIC or any listed item's entry is not PUBLIC (`annotated_sensitivity`).
- API: routers at `/collections` and `/collection-items` in `config/api.py`; list paged
  (`LimitOffsetPagination`, query `tags`, `favorite`); `CollectionOut` = vault
  `EntryOut` + `description`, `item_count`; `CollectionIn`, `CollectionPatch`;
  `ItemIn {entry: UUID, note: str = "", position: int | None = None}`, `ItemPatch {note,
  position}` (only keys sent reach `changes`); `GET …/items` answers a whole list.
- Admin (`admin.py`, PRIVATE mode as every admin):
  - `CollectionAdmin(EntryAdminMixin, …)` like `NoteAdmin`: fields `name`, `description`
    (`Textarea(rows=5)`), `tags`, `favorite`, NSFW, override; list columns Tên · Số mục
    · Tag · ★ · Cập nhật; filters `TagFilter`, `favorite`; `save_model` → create/update,
    `save_entry_extras`, `save_sensitivity`, as notes.
  - `ItemInline(TabularInline)`, title "Các mục", `extra=3`, the spec's help as its
    description; `get_queryset` from `list_items` order (rank annotated); form fields
    `rank` (IntegerField "Thứ tự", not required), `entry` ("Mục", an `EntryChoiceField`
    over `addable_entries`, label "Tên (Loại)", `disabled` on saved rows), `note`
    (`Textarea(rows=2)`, `autocomplete="off"`), Django's delete box labelled "Xóa".
  - The formset `clean()` checks, before any write, with the services' functions and
    messages: `clean_item_note`, `check_rank`, `check_item_entry`; a duplicate entry
    among kept and new rows; saved row ids ≠ `list_items` ids → `ItemsChanged` message
    as a non-form error.
  - Saving (`save_related`, after `save_model`): remove ticked rows; `update_item` for
    changed notes; `add_item` for new rows; then `reorder_items` with
    `order_by_typed_numbers` over kept and new rows. (Amended in review: no re-check
    at save time; the formset `clean()` runs under the admin's IMMEDIATE transaction.) No `CollectionItem`
    admin page of its own.

## Files and functions (outside the new app)
1. `config/settings/base.py` `INSTALLED_APPS`; `config/api.py` the two routers;
   `pyproject.toml` import-linter `containers` gains `apps.collection`.
2. `shared/text.py` `clean_multiline`; `apps/knowledge/services.py` `clean_body` uses it.
3. `backend/tests/test_outbox_complete.py`: `SYNC_TABLE` `"collection.collection":
   ENTRY`, `"collection.collectionitem": RECORD`; the service list gains
   `create_collection`, `update_collection`, `add_item`, `update_item`, `remove_item`,
   `reorder_items` (a move renumbering two items), and the checks
   (`check_item_entry`, `clean_item_note`, `check_rank`, `order_by_typed_numbers`) as
   "a check".
4. `backend/tests/canary/factory.py` and `probes.py`: the spec's canary fixtures and a
   probe for every route above, writes included; module search and dedup bodies; the
   export.
5. `backend/tests/test_migrations.py` (the two tables), `test_api.py` OpenAPI paths,
   `test_architecture.py` if a list of apps needs the new one.

## Tests first (one line per rule)
- `clean_multiline`: NFC; CRLF, CR → LF; trimmed (knowledge's body tests still pass).
- description: empty ok; 2 000 ok, 2 001 → `InvalidCollection` text; item note: 1 000
  ok, 1 001 → `InvalidItemNote` text; `check_rank`: 0, 32 768, `True`, `"1"` refused.
- create/update collection: names required; PUBLIC refuses NSFW, PRIVATE override,
  PUBLIC pin; only `description`; `{}` or same → same `rev`; hidden, trashed → 404.
- add: last by default (ranks 1, 2, 3); `position=1` in PRIVATE renumbers; in PUBLIC mode
  `position` < last → `CollectionOrderNeedsPrivateMode`, = last or past it → last;
  duplicate → `DuplicateCollectionItem`, nothing written; a collection → `NestedCollection`;
  hidden or trashed entry or collection → not found; outbox row, ends' `rev` unchanged.
- update: resend the shown rank and same note → no write; move in PRIVATE renumbers only
  changed rows; move in PUBLIC refused; key `entry` → `InvalidCollectionItem`.
- remove: PUBLIC and PRIVATE; hidden item → not found.
- `reorder_items`: exact visible set required (missing, extra, foreign id →
  `ItemsChanged`); PUBLIC refused; only changed rows written.
- `order_by_typed_numbers`: walk-through 2; A B C D with D → 2 gives A D B C; equal
  numbers (moved first, then old order, then new rows); no number → last in typed order;
  hypothesis: output is a permutation of the input keys.
- `list_items`/`item_count`: PUBLIC ranks 1…k with no gap and count k; hypothesis over
  random item sensitivities (PUBLIC view == PRIVATE view minus hidden, renumbered);
  trashed entry vanishes, restored returns, purged entry or collection removes items;
  a trashed collection answers 404 and, restored, has its items in the same order.
- search: by description; not by an item's name or note; dedup kind
  `collection.collection`.
- export: columns; item line with " — " note and one line; PUBLIC file without hidden
  items or PRIVATE collections; riêng tư mark when any listed item is PRIVATE.
- admin: walk-throughs 1–3 (list row values and date, the table in order, typed-number
  reorder, delete box, every row error shown with nothing written, `ItemsChanged` on a
  stale form, collections not offered in Mục); writes only through services.
- canary scan over the new probes; owner-text checks pass for the new models and forms.

## Risks
- The inline formset is the hardest part: Django saves inlines itself unless
  `save_related`/`save_formset` is overridden; make sure no `formset.save()` writes
  models directly (an outbox test on the admin save catches it).
- Reranking reads the visible items in the request's mode; in the admin (PRIVATE) that
  is every live item, so trashed ones keep their position (the spec's known limit).

## What the owner can use
Bộ sưu tập in admin: create, describe, tag, star collections, add, annotate, reorder and
remove items; `collections.md` export.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md` (Bộ sưu tập) and the
data-model doc and diagram when closing.

## Review
Round 1 (Claude, 2026-12-14). Gate green (854 s); pushed `b457e7d`. Privacy review: no
blocker or important finding.

**Important 1 — the model constraint check runs on new inline rows** (verified by a
probe test). `backend/apps/collection/admin.py:99` `ItemForm`: Django's
`ModelForm._post_clean` calls `validate_constraints()`, and the inline formset adds
`collection` to the form's fields, so `collection_item_once` is checked against the
database for each new row.
- A: walk-through 3 with a saved `Phim B` and a new row `Phim B`: the row shows
  "Mục này đã có trong bộ sưu tập." twice (field error and non-field error).
- B: Xóa ticked on `Truyện A` and `Truyện A` picked in an empty row: the save is refused
  with that message, though the spec removes first and the formset allows it.
- Fix: in `ItemForm`, override `validate_constraints(self) -> None` to skip it, with a
  docstring saying why (the formset checks duplicates over the saved set the snapshot
  guarantees; `add_item` and the DB constraint enforce it on write). Tests: in
  `test_admin_row_errors_write_nothing`, assert `errors[1].non_field_errors() == []`;
  a new admin test that removes a saved item and adds the same entry in one save (302,
  one item, the new note, outbox has the tombstone and the insert).

**Nits** (fix in the same round)
1. `models.py:47` comment and `tests/test_items.py:81` test: on SQLite a small and a big
   integer field are the same 64-bit column with the same validator range, so the
   comment's reason and the test name are wrong. Keep the field (the spec and this plan
   are amended); rewrite the comment as "stored order, not a rank: may exceed the rank
   limit after many appends; only ranks among visible items are shown, accepted or
   compared", and drop or rename that test so it states what it checks.
2. `admin.py:320` (`formset.check_snapshot` in `save_formset`) and `admin.py:352`
   (`change_view` catching `ItemsChanged`) are unreachable: `transaction_mode` is
   IMMEDIATE (`config/settings/base.py:80`) and `changeform_view` holds the write lock
   from before `clean()`. Remove both (plan amended).
3. `services.py:121`: an unknown key in `update_collection` raises a new
   `InvalidCollectionChange` "Bộ sưu tập chỉ đổi được mô tả." (spec amended; one
   message per rule). Test it in the service and through `PATCH` (`{"name": "x"}` →
   400 with that text). Add it to the owner-text checks if they list messages.
4. `tests/test_collections_http.py:167`: assert the PRIVATE collection's row carries the
   riêng tư mark, and add a negative control: an all-PUBLIC collection's row stays
   unmarked in the "gồm cả mục riêng tư" export.
5. `tests/test_collections_admin.py:106-110`: drop `before` and `assert len(items) ==
   before` (the next assertion checks the exact list).
6. Canary (`backend/tests/canary/probes.py:1137-1152`): add a `PATCH
   /api/collection-items/{id}` probe with body `{"position": 1}` and a variant of the
   `PUBLIC_COLLECTION` item POST with `"position": 1`, so the PUBLIC order paths are
   scanned; make one hidden item's entry PRIVATE by `sensitivity_override` instead of
   NSFW (`factory.py:204`).
