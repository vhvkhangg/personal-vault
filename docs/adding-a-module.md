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

## Default sensitivity
PUBLIC or PRIVATE, and which records may differ. NSFW → PRIVATE.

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
external system.

## 3. Wire it up

- Add `"apps.<label>"` to `INSTALLED_APPS` in `config/settings/base.py`.
- Mount the router in `config/api.py`.
- Add the app to the import-linter layer contract in `pyproject.toml`.
- If the module adds endpoints, make sure its PRIVATE test data includes
  `CANARY-PRIVATE` so the canary scan covers it.
- If it registers a search source (`vault.search_sources`), the source reads only the
  entry's own records, and a test shows that a PRIVATE linked record's name (a credit,
  a relation) does not find the PUBLIC entry in PUBLIC mode.

## 4. Continue as a normal slice

Plan → tests first → implement → `/check` → review → commit → docs
([workflow.md](workflow.md)).
