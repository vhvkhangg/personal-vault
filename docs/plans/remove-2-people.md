# Plan: a person's relationships with the owner only

**Goal**: "Quan hệ với tôi" is chosen on the person's own page, one or several, "Người lạ" by default. The table, pages and addresses that link two people are gone. Starts after `remove-1-films.md` is on `main`.
Spec, read first: `docs/modules/people.md` → Slice 1 (all of it; every text word for word). Read also `FollowDecision` with its service and selectors (the pattern of a child row), `TaggedEntryForm` and `TagFilter` in `vault/admin_kit.py` (tick boxes and a filter over child rows).
Approved by the owner (2026-12-27): the spec; deleting the table (destructive migration); the content of the sync bundles that follows. No real data exists: relationships of today are not converted. No new dependency.

## Code (`backend/apps/people/`)
- `models.py`: `Relationship` and its texts go. `RelationshipKind` gets `STRANGER = "stranger", "Người lạ"` first. `Person.relationship_note` (`RELATIONSHIP_NOTE_MAX_LENGTH = 200`), `Person.lost_contact`.
  `PersonRelationship` ("quan hệ với tôi", also as plural; id UUIDv7, `person` CASCADE `related_name="relationships"` label "người", `kind` label "quan hệ", `__str__` the id, no `rev`): unique (person, kind), and a check that `kind` is not `stranger`, each with a Vietnamese text
  ("Người này đã có quan hệ này."; "“Người lạ” là khi chưa chọn quan hệ nào.").
- One migration: the old table deleted, the new one and the two columns added, and every `vault.SyncChange` row of `people.relationship` deleted, sent or not (made-up data of a try run: a push or a resend would look for a table that is gone). It depends on the newest `vault` migration.
  Reverse: `RunPython.noop`, deleted rows do not come back; historical models only. `sync.AppliedChange` and `sync.Conflict` are left alone: the try data has never synced with a second machine.
- `services/people.py`: the relationship services and errors go. `PersonDetails.relationships: Sequence[str] = ()`, `relationship_note`, `lost_contact`; the three in `PERSON_FIELDS`. One function turns a choice into what is stored: unknown kind, null or not a list → `InvalidPersonValue`, as for a `lost_contact` that is not a bool (null too) and a null `relationship_note`; "Người lạ" and doubles dropped.
  "Chính tôi" with any of the three, on the **result** of the change (role alone changed too): `MeHasNoRelationship` with the spec's text; a public check function that the form asks too, as `refuse_second_me`.
  New `sync_checks.py`, registered in `apps.py` with `register_edit(Person, …)` as in `feed`: the same check on the row and its children, so that a version the owner mixes in a conflict or from "Bản cũ" cannot make a "Chính tôi" with a relationship.
  Rows are written in the person's transaction: only those missing added, only those no longer chosen deleted; one stamp for the whole change, none when nothing changed.
- `selectors/people.py`: what read two people goes (`ENDS`, `RelationshipView`, …; `PersonRef` stays where credits use it). `list_people` gets `relationship` and `lost_contact`; `list_people` and `get_person` load the rows with one extra query, through `visible_children(owner="person")`.
  `relationship_kinds(person)`: in the order of the enum, `[STRANGER]` for none, `[]` for "Chính tôi"; `relationship_text(person)`: the labels joined by ", ". The API, admin and export all read these two. They read only the rows already loaded and never query, so they join `PURE_SELECTOR_HELPERS` in `test_architecture.py`.
- `api.py`, `schemas.py`, `config/api.py`: the relationship routes and router go; `PersonIn`, `PersonPatch`, `PersonOut` get the three fields; the two query filters.
- `admin/people.py`: `RelationshipAdmin` and the read-only list go. `PersonForm`: tick boxes, "Người lạ" ticked on the add page and for a person with none, nothing ticked for "Chính tôi". The list: the column after "Loại người", a `SimpleListFilter` over `RelationshipKind`, `lost_contact`.
- `exports.py`: the column of the spec after "Loại", empty for "Chính tôi". `search_sources.py`: the note of the relationship joins.
- Elsewhere: `RECORD_LABELS` in `vault/selectors/outbox.py`; comments that name relationships (`visibility.py`); `test_architecture.py`: `NOT_CHOSEN_TOGETHER` stays, empty; `people.relationship` and `people.person` leave `NO_EDIT_CHECK`, `people.person` joins the checked ones.

## Tests first
- `test_relationships.py`, rewritten: none, `["stranger"]` and `[]` are the same and store no row; `["friend", "colleague"]`; `["stranger", "friend"]` is friend; doubles; replacing keeps the row (its id) of a kind that stays; an unknown kind, a non-list, a note of 201 characters, null for each of the three refused (400, never 500);
  the note NFC and trimmed; one stamp per change, none for the same choice in another order; "Chính tôi": each of the three refused on create and update, a role change alone refused, "Người lạ" accepted; the database refuses `stranger` and a second row of a kind.
- Filters: each kind, "Người lạ" (never "Chính tôi"), `lost_contact`, two together; a hidden or trashed person never appears; the number of queries is the same for 2 and 20 people (list, API, export).
- API: walk-throughs 1 to 5; answers for none and for "Chính tôi"; the old addresses 404; a hidden person 404 for reads and writes. Admin: walk-throughs 1 to 5, the filters, the refusal keeps what was typed, a stale form refused after the relationships changed elsewhere, escaping of a note with `<b>`.
- Export: the three shapes of the column. Search: found by the relationship note; an NSFW person not in PUBLIC mode.
- `backend/tests/test_migrations.py`: two linked people before: afterwards both are there as "Người lạ", no change, sent or not, names `people.relationship`. The assertions there about `people_relationship` and `recorded("people.relationship")` follow.
- Sync (`test_round_trip`, `test_pick_fields`, `test_take_back`): relationships travel with the person; both machines changed them: one choice, "Quan hệ với tôi"; an old version brings them back. The role "Chính tôi" of one side with a relationship of the other: refused with "Chưa lưu được: " and the text, nothing written, in a conflict and in "Bản cũ". Tests that used the old link as "a record between two entries" (`laptop.py`, `test_apply`, `test_delete_list`, `test_resolve`, `test_public_sync`, `test_comparison`, `test_old_versions`, `test_take_back*`, `test_stale_*`, `test_admin_modes`) keep what they prove with a credit; one goes only if the same test with a credit is already there, and the answer names it.
- `visible_links` keeps its property test, on credits. Canary: NSFW people with a relationship and the canary in the relationship note; probes for the filters and writes; `test_only_a_purge_cascade_may_touch_private_link_rows` proves the same with a credit (a trashed normal person credited in an NSFW work; add it to the factory if missing); `test_owner_text.py`, `test_outbox*.py` follow.

## Checks to run
The tests of `people` and `vault`; in `backend/apps/sync/tests` the files named above; in `backend/tests`: `test_architecture.py`, `test_owner_text.py`, `test_migrations.py`, `test_outbox.py`, `test_outbox_complete.py`;
the canary scan with `-k "people or person or relationship or credit or cascade"`; the light `check.py` steps.

## Done when
Every rule, text and walk-through of the spec part has a passing test, no rule of sync, deletion or privacy lost its test, and nothing in the code names the old table except old migrations and their tests. No existing migration is changed. A behaviour the spec leaves open: stop and report.
