# Coding principles

Apply each principle where it removes a real problem, never as ceremony.

## Priority order
Correct and safe → easy to understand → easy to change → short.

## KISS / YAGNI
- Follow the "simplest complete change" ladder in `CLAUDE.md` (adapted from Ponytail).
- No code "for later": no unused parameters, hooks, settings or abstractions.
- Prefer a Django or standard-library feature over custom code.

## DRY
- One piece of knowledge in one place: a business rule, a privacy rule or a validation
  lives in exactly one function. Callers reuse it.
- Similar-looking code is merged only on the third copy, and only when the copies change
  for the same reason.

## SOLID, at Django scale
- **S**: one service function per use case; views, schemas and admin stay thin.
- **O**: a registry only where new variants are certain (import formats, platforms, RAG
  sources, dedup checkers). Adding a variant must not edit a central `if` chain.
- **L**: `Fiction` and `Film` honour the `Work` base contract; a subclass never weakens
  validation or changes the meaning of an inherited field.
- **I / D**: external systems (Ollama, Drive folder, keyring, RSS, clock, filesystem) sit
  behind a small `Protocol` in `adapters.py`; tests pass a fake.

## Clean Architecture, Django style
- Layers per app: `api → services / selectors → models`. External systems only through
  `adapters.py`. `import-linter` enforces this.
- Writes go through `services.py` (they record the sync outbox). Reads go through
  `selectors.py` (they apply the privacy filter).
- Another app may import only this app's `services` and `selectors`, never its models.
- No business logic in views, schemas, admin, signals, model `save()` overrides or
  migrations (data migrations call plain functions, see `/migration-review`).
- `backend/shared/` holds pure functions with no models and no Django imports where
  possible (ids, text normalisation, crypto, clock).

## Clean Code
- English names that match `docs/glossary.md`.
- Short functions, few parameters, keyword-only arguments after the first one or two.
- No boolean flag parameters that switch behaviour; write two functions.
- Enums (`models.TextChoices` / `enum.StrEnum`) instead of magic strings.
- Full type hints; `mypy` strict for `backend/`.
- Domain exceptions (`class EntryNotFound(VaultError)`); never `except Exception: pass`.
  Catch only what you can handle; let the rest surface.
- Comments explain *why*, not *what*. No commented-out or dead code.
- No `print()` (ruff `T20`); use `logging` with IDs only (see `privacy.md`).

## Design patterns
Use one only for a real problem, and name it in a comment or docstring
(`# Pattern: Strategy — one importer per file format`).
- Expected: Strategy/Registry (importers, exporters, dedup checkers), Adapter (Ollama,
  Drive, keyring), Template Method (`Work`), Facade (`assistant`).
- Avoid: signals for business logic, global Singletons, a Repository layer over the ORM.
