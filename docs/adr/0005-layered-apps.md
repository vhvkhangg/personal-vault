# ADR-0005: Layered apps with adapters, checked by import-linter

Date: 2026-11-24 · Status: accepted

## Context
The project grows module by module, written by an AI and maintained by an owner who
does not read code. Business rules in views, signals or admin are hard to find and easy
to bypass, which is dangerous for the privacy filter and the sync outbox.

## Decision
Each app is layered `api → services / selectors → models`; external systems (Ollama,
Drive folder, keyring, RSS, clock) sit behind a `Protocol` in `adapters.py`. Writes go
only through services, reads only through selectors. Between apps, only services and
selectors are imported. No business logic in views, schemas, admin, signals or
`save()`. `import-linter` (layers) and an architecture test (cross-app imports) enforce
it in `/check` and CI.

Named exceptions (ADR-0004): any app may subclass `apps.vault.models.Entry` and
register its kinds with `apps.vault.kinds.register` (added 2026-11-25, Phase 2 slice 3).
Reading `Entry.objects` from another app would bypass the filter; review catches it.

Added 2026-11-26 (Phase 3 slice 1, the first module): a module may also import
`apps.vault.models.Work` and the enums and limits its fields use (`ReleaseStatus`,
`ProgressStatus`, `NameLanguage`, `NAME_MAX_LENGTH`), `apps.vault.search_sources.register`
for its search text, and the shared API shapes `apps.vault.schemas.EntryOut`, `ErrorOut`,
`NameIn` and `MAX_TAG_FILTER`. Nothing else, never a submodule of `selectors`/`services`
nor a `_` name; `tests/` folders may set up any app's rows. The list lives in
`backend/tests/test_architecture.py` (`ALLOWED_NAMES`).

## Consequences
- The privacy filter and the sync outbox each live in one place.
- Small amount of extra code (a selector even for simple reads).
- Tests swap adapters for fakes without patching internals.
