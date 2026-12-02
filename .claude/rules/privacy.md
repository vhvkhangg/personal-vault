# Privacy implementation rules

What PUBLIC/PRIVATE means, why, and the full design: `docs/privacy.md`. This file is the
short checklist for writing code. Changing any rule here needs the owner's approval.

## The model
- Two display modes per session: PUBLIC (default) and PRIVATE (6-digit PIN). PRIVATE
  ends after 10 minutes without a user action, on the lock shortcut, and when the app
  process restarts. Polling requests never refresh the timer.
- Effective sensitivity: NSFW → PRIVATE; per-record override (a PUBLIC one only where
  the kind's pin rule allows it: "Chính tôi" never); module default; otherwise
  PRIVATE. Unknown entry kinds and unconfigured Reader sources are PRIVATE.
- Derived data (search rows, chunks, exports, backlinks, counts) takes the most
  restrictive sensitivity of every record it draws from; a link row is visible only if
  both ends are.
- **Unknown mode means PUBLIC.** Unknown sensitivity means PRIVATE.

## Where the filter lives
- Only the module's `selectors.py`, built on the shared visibility filter in `vault`.
  Never filter in a view, schema, template, serializer or the frontend.
- Selectors take `mode` as a keyword-only argument with no default (no global state, no
  thread-locals). Prefetches use the filtered queryset.
- `api.py` and `schemas.py` never touch the ORM (`.objects`, `get_object_or_404`,
  raw SQL); an architecture test enforces it.
- Services that take an id resolve it through a mode-aware selector (hidden id → 404).
- Sync, backup and indexing use the internal read scope in `vault`, never `api`/`admin`.
- Django admin is a PRIVATE-mode tool: it redirects to the PIN screen in PUBLIC mode.

## What PUBLIC mode must never expose
PRIVATE data must not appear in any list, detail, search, autocomplete, dedup result,
dashboard, aggregate count, thumbnail, export, RAG answer or citation, conflict, or link.
- PRIVATE detail returns **404**, never 403.
- Links to PRIVATE entries vanish: no name, count or placeholder.
- Dedup: the fixed constants "Đã có trong mục riêng tư" (exact) and "Có thể trùng với
  một mục riêng tư" (fuzzy), with no id, name or field.
- `include_private`-style options work only in PRIVATE mode.
- Media is served only through a mode-aware view, never as a static file.
- Caches are keyed by mode.

## URLs, browser, logs, errors
- No names in URL path, query string or `<title>`; search and dedup terms go in POST
  bodies. Logged-in responses send `Cache-Control: no-store`. Name and search inputs use
  `autocomplete="off"`.
- Model `__str__` returns the id only (Entry and child models).
- Logs carry IDs only. Never log titles, names, content, PIN, passphrase or tokens.
- Error messages never include PRIVATE field values; constraint errors on PRIVATE
  records return the fixed private-entry message.

## Claude and external services
- Never read or write the real data dir (`%LOCALAPPDATA%\PersonalVault` or
  `PV_DATA_DIR`) and never run with `config.settings.prod`; the `guard_paths` hook asks
  or denies. Use dev settings and synthetic data.
- Context7 and web searches receive only library names, versions and generic technical
  topics. Never paste owner data, record contents, data-dir paths or Ideaverse text.

## Tests (see `testing.md` and `docs/privacy.md` → How it is tested)
- Every new endpoint, search path, export or RAG source is covered by the canary scan
  (with real inputs, positive control in PRIVATE mode, differential check).
- Visibility rules get a hypothesis property test, or a test over every combination
  when the space of states is small and finite (owner, 2026-12-02).
- Run `/privacy-audit` and the `privacy-reviewer` agent when a diff touches selectors,
  API, search, export, sync or RAG.
