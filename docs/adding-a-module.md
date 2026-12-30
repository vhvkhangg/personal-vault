# Adding a module

Recipe used by `/new-module`. A module is one Django app under `backend/apps/<label>/`.
The label is permanent ([ADR-0001](adr/0001-permanent-app-labels.md)); confirm it with
the owner first.

## 1. Spec (`docs/modules/<label>.md`)

Use this outline, kept to what the slice needs:

```markdown
# <Module name> (`<label>`)

## Purpose
One paragraph: what the owner uses it for.

## How the owner uses it
Two to four everyday walk-throughs with real-looking example values (what the owner
opens, types and sees, the messages included). Each one becomes a test.

## NSFW
Whether its records can be marked NSFW (only stories, films, people, accounts and collections can; default no).

## Models
| Model | Inherits | Fields (name: type, constraint) | Notes |

## Use cases (services)
- `create_x(...)`: rules it enforces, errors it raises.

## Reads (selectors)
- `list_x(mode, ...)`: filters, ordering, pagination.

## API
| Method | Path (UUIDs only) | Purpose |

## Privacy notes
Links, dedup, counts, exports, RAG chunks this module adds.

## Open questions
Ranked, each with a default.
```

## 2. Create the app

```
backend/apps/<label>/
  __init__.py
  apps.py        AppConfig with name "apps.<label>" and label "<label>"
  models.py      models inherit vault.Entry for main records
  services.py    writes
  selectors.py   reads, start from the vault visibility filter
  api.py         ninja Router, mounted in config/api.py
  schemas.py     ninja Schemas (input and output)
  admin.py       ModelAdmin using services for writes
  migrations/__init__.py
  tests/__init__.py, tests/factories.py, tests/test_<topic>.py
```

Create only the files the slice uses; add `adapters.py` when the module talks to an
external system. A file past ~400 lines becomes a package (`people` has
`services/`, `selectors/`, `admin/`); the registered pieces live in their own files
(`exports.py`, `search_sources.py`).

## 3. Wire it up

- Add `"apps.<label>"` to `INSTALLED_APPS` in `config/settings/base.py`.
- Mount the router in `config/api.py`.
- Add the app to the import-linter layer contract in `pyproject.toml`.
- In `AppConfig.ready()` register each entry kind with `vault.kinds.register` (`can_be_nsfw=True` only if
  its records can be marked), its search source and its exporter (`portability.exporters.register`).
  `apps/people/apps.py` is the example.
- Entry writes go through the vault services (`create_named_entry` for a new entry with
  its names, `save_with_stamp`, and the tag services); writes to the module's other
  synced models go through
  `insert_record`, `save_record` and `delete_record`, which record the sync outbox.
- Add every new model to `SYNC_TABLE` in `backend/tests/test_outbox_complete.py`. The
  sync record table ([modules/sync.md](modules/sync.md) → Slice 2) decides how it
  travels: an `Entry` subclass is an entry; a model with a `rev` is its own record; a
  model without a `rev` is a child of its **first** foreign key to an `Entry` and travels
  with that entry. A row that points at two entries (a ledger line with a wallet and a
  counterparty) is therefore a link row with its own `rev`, not a child.
- A link row between two entries (`people.Credit`, `collection.CollectionItem`) has its own
  `rev`, leaves its ends unstamped, is read through `vault.visible_links` (visible only
  when both ends are), and its foreign keys say what a purge does (`CASCADE` or
  `SET_NULL`); add its canary fixtures.
- A model that stays on one machine (like feed's new articles) goes in `NOT_SYNCED`
  in `backend/apps/vault/internal.py` as well as in `SYNC_TABLE`. A new synced record
  model gets its Vietnamese name in `RECORD_LABELS` (`vault/selectors/outbox.py`).
- A check that a received row must pass beyond its constraints (finance's category
  flow) registers with `vault.record_checks.register` and raises `IntegrityError`.
- In a conflict the owner picks a side per field ([modules/sync.md](modules/sync.md) → Choosing per field). Fields that
  say something only together (an amount and its wallet) register with `sync.hooks.register_together`; a rule of the
  services that a mixed version could break registers with `vault.record_checks.register_edit`, or the record gets its
  reason in `NO_EDIT_CHECK` of `backend/tests/test_architecture.py`.
- Optional registries in `AppConfig.ready()`: a RAG chunk source
  (`assistant.entry_sources.register`, in `chunk_sources.py`, which reads only the
  entry's own records, like a search source) and an importer
  (`portability.importers.register`). `apps/location/apps.py` and `apps/fiction/apps.py`
  are the examples.
- Admin: entry admins use the shared kit (`vault/admin_kit.py`: `TitledEntryForm`,
  `TaggedEntryForm`, `EntryAdminMixin`), as `apps/knowledge/admin.py` does. Every name
  the owner reads is Vietnamese (`verbose_name`, help texts with an example, messages
  as `public_message` sentences); `backend/tests/test_owner_text.py` checks them.
  A whole number uses `WholeNumberField`, one with decimals `NumberBox`: a browser's own number box loses a mistyped
  number without a word (`backend/tests/test_number_boxes.py` refuses it). A date uses `DateBox`, the calendar of the admin; dates
  are read and shown day first (`config/formats/vi/formats.py`, checked by `backend/tests/test_typed_dates.py`).
  `__str__` stays the id, but no page may show one: the admin says `record_name` (`shared/admin_names.py`; an entry's is its
  primary name), checked for every registered model by `backend/tests/test_admin_names.py`.
- Another app may import only this app's `services` and `selectors`; a dependency
  between feature apps runs one way only (`backend/tests/test_architecture.py`).
- If the module adds endpoints, make sure its NSFW test data includes
  `CANARY-PRIVATE` so the canary scan covers it.
- If it registers a search source (`vault.search_sources`), the source reads only the
  entry's own records, and a test shows that an NSFW linked record's name (a credit,
  a relation) does not find the normal entry in PUBLIC mode.

## 4. Continue as a normal slice

Plan → tests first → implement → `/check` → review → commit → docs
([workflow.md](workflow.md)).
