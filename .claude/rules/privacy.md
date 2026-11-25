# Privacy implementation rules

What PUBLIC/PRIVATE means and why: `docs/privacy.md`. This file is how to code it.
Changing any rule here needs the owner's approval first.

## The model
- Two display modes per session: PUBLIC (default) and PRIVATE (unlocked by a 6-digit
  PIN, auto-locks after 10 minutes idle).
- Every `Entry` has a sensitivity: PUBLIC or PRIVATE. Resolution order: NSFW flag →
  PRIVATE; per-record override; module default; otherwise PRIVATE (fail-closed).
- **Unknown mode means PUBLIC.** Unknown sensitivity means PRIVATE.

## Where the filter lives
- The only place that decides visibility is the module's `selectors.py`, built on the
  shared visibility helper in `vault`. Never filter in a view, schema, template,
  serializer or the frontend.
- Every selector takes the privacy mode as an explicit argument (no global state, no
  thread-locals). API handlers pass the mode read from the session.
- Admin and management commands that read data also go through selectors.

## What PUBLIC mode must never expose
PRIVATE data must not appear in any list, detail, search, autocomplete, dedup result,
dashboard, aggregate count, thumbnail, export, RAG answer or citation, or link.
- Detail of a PRIVATE record in PUBLIC mode returns **404**, never 403 (403 confirms it
  exists).
- A link from a PUBLIC entry to a PRIVATE one is removed entirely: no name, no count,
  no placeholder.
- Dedup in PUBLIC mode that matches a PRIVATE record returns only the fixed message
  "already exists in a private entry" with no id, name or field.
- Aggregates (`count`, `sum`, charts) are computed over the filtered queryset.
- RAG retrieves only chunks whose stored sensitivity is PUBLIC.

## URLs, logs, errors
- URLs carry UUIDs only, never titles or names (browser history and autocomplete leak).
- Logs carry IDs only. Never log titles, names, content, PIN, passphrase or tokens.
- Error messages and exceptions shown to the user never include PRIVATE field values.

## External services used by Claude
- Context7 and web searches receive only library names, versions and generic technical
  topics. Never paste code that contains owner data, record contents, paths under the
  app data dir, or anything from Ideaverse.

## Tests (see `testing.md`)
- Any new endpoint, search path, export or RAG source must be covered by the canary
  test (`CANARY-PRIVATE` in every PRIVATE test record, then assert no PUBLIC-mode
  response contains it).
- Visibility rules get a hypothesis property test.
- Run `/privacy-audit` and the `privacy-reviewer` agent when a diff touches selectors,
  API, search, export, sync or RAG.
