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
Only those two names may be imported. Reading `Entry.objects` from another app would
bypass the filter; review catches it.

## Consequences
- The privacy filter and the sync outbox each live in one place.
- Small amount of extra code (a selector even for simple reads).
- Tests swap adapters for fakes without patching internals.
