# Architecture

Requirements: [PROJECT-BRIEF.md](PROJECT-BRIEF.md). Hard-to-reverse choices: [adr/](adr/).

## System context

One Python process on each Windows machine, opened in the browser at `127.0.0.1`.
No server, no Docker, no internet exposure.

```mermaid
flowchart LR
  owner([Owner in browser]) -->|127.0.0.1| app[Personal Vault<br/>waitress + Django]
  app --> db[(SQLite WAL<br/>%LOCALAPPDATA%\PersonalVault)]
  app -->|read only| idea[[Ideaverse vault]]
  app --> ollama[Ollama, local]
  app --> drive[Google Drive for desktop folder<br/>PV-Sync · PV-Backup · media]
  app --> keyring[Windows Credential Manager]
  drive <-.->|Google syncs files| other[Other machine]
```

- **Process:** waitress serves Django; whitenoise serves static files and, from the UI
  phase, the built React app. A `scripts/start.cmd` shortcut starts it.
- **Data:** one SQLite file in WAL mode in the app data dir, never in the repo and never
  inside the Drive folder (an open SQLite file must not be synced).
- **Sync and backup** go through files in the Drive for desktop folder; Google's client
  moves them. The app never calls Google APIs. See [sync-backup.md](sync-backup.md).
- **RAG** calls the local Ollama HTTP API only. No cloud LLM.

## Code layout

```
backend/
  config/   settings (base, prod, dev, test), env, urls, ninja API root, wsgi
  shared/   pure functions: ids, text normalisation, crypto, clock
  apps/     one Django app per module (labels are permanent, ADR-0001)
  tests/    cross-app tests: canary privacy scan, architecture checks
scripts/    check.py (quality gate), start.cmd
```

## Layers inside an app (ADR-0005)

```mermaid
flowchart TD
  api[api.py + schemas.py<br/>HTTP in/out, thin] --> services[services.py<br/>writes, one use case each]
  api --> selectors[selectors.py<br/>reads, privacy filter]
  services --> selectors
  services --> models[models.py]
  selectors --> models
  services --> adapters[adapters.py<br/>Protocol + real implementation]
  admin[admin.py] --> services
  admin --> selectors
```

- `api` never touches models directly; `admin` uses services for writes.
- `adapters.py` wraps an external system (Ollama, Drive folder, keyring, RSS, clock)
  behind a small `typing.Protocol`; tests inject a fake.
- `import-linter` checks the layers on every `/check`; `backend/tests/` checks the
  cross-app rule below.

## Dependencies between apps

```mermaid
flowchart BT
  shared[shared]
  users[users] --> shared
  vault[vault: Entry, tags, names, search, trash] --> shared
  features[feature apps<br/>fiction · film · people · finance · feed · location<br/>media · knowledge · collection · journal · …] --> vault
  cross[cross-cutting apps<br/>portability · sync · assistant · reader] --> vault
  features -. register into .-> cross
```

- An app may import another app's `services` and `selectors` only, never its models.
  The exceptions are named, each with its reason, in `ALLOWED_NAMES` of
  `backend/tests/test_architecture.py`: the shared base records and enums of
  `vault.models`, the shared schemas and admin kit, the registries (`vault.kinds`,
  `vault.index_hooks`, `vault.record_checks`, `vault.mark_hooks`, `vault.name_keepers`,
  `vault.entry_boxes`, `vault.entry_statuses`, `sync.hooks`,
  `assistant.entry_sources`, the portability exporters and importers) and
  `people.imports` (the credit columns of the CSV/JSON import,
  [modules/portability.md](modules/portability.md)).
- `vault` and `shared` never import feature apps.
- Feature apps may depend on each other in one direction only, never in a cycle: today
  `fiction` and `film` → `people` (credits), `film` → `fiction` (adapted from), and
  `location` and `knowledge` → `media` (the photos of a place, the pictures of a note).
  `backend/tests/test_architecture.py` forbids the reverse.
- Cross-cutting apps never import feature apps. Feature apps register their handlers
  (exporter, RAG source) into the cross-cutting app's registry in `AppConfig.ready()`
  (Registry pattern). `sync` reads every synced model through `vault.internal` by the
  record table's rules ([modules/sync.md](modules/sync.md) → Slice 2). An architecture test checks that `vault` imports no other app.
- `assistant` may import `reader` (`selectors`, `sources`, `scan_hooks`) and `vault`
  (`index_hooks`, `selectors`, `services`) and nothing else; `reader` learns of new
  scans' consumers only through its `scan_hooks` registry, `vault` of entry writes'
  consumers only through its `index_hooks` registry, and `fiction`, `film` and
  `location` hand their entry text to `assistant.entry_sources`
  ([modules/assistant.md](modules/assistant.md)).

## Settings

- `config/settings/base.py` holds everything shared and has no side effects; `prod.py`
  (real use), `dev.py` (default for `manage.py`) and `test.py` set the data dir, secret key
  and database. Secrets and machine paths come from `.env` (`.env.example` lists the keys).
- Data dirs: `%LOCALAPPDATA%\PersonalVault` (prod: database, sealed copies of the pictures, signing key),
  `%LOCALAPPDATA%\PersonalVault-dev` (dev), `%LOCALAPPDATA%\PersonalVault-try` (`scripts\try.cmd`: the prod
  settings on test data), a temporary dir (test). Development and tests never touch real data.
