# Privacy implementation rules

What is hidden, why, and the full design: `docs/privacy.md`. This file is the
short checklist for writing code. Changing any rule here needs the owner's approval.

## The model
- Two display modes per session: PUBLIC (default) and PRIVATE (6-digit PIN). PRIVATE
  ends after 10 minutes without a user action, on the lock shortcut, and when the app
  process restarts. Polling requests never refresh the timer.
- **Only an entry marked `nsfw` is hidden** (owner, 2026-12-22): PUBLIC mode leaves it out, PRIVATE
  shows all. Only stories, films, people, accounts and collections can get the mark, and only with the PIN.
- Derived data (search rows, exports, backlinks, counts) is hidden when any record it draws
  from is; a link row is visible only if both ends are. The AI never reads an NSFW entry.
- **Unknown mode means PUBLIC.**
- In the API the path decides: `/api/nsfw/…` (only with the PIN) is PRIVATE and its lists hold only NSFW entries; the rest of `/api/` is
  always PUBLIC. A list endpoint of a kind that can be NSFW passes `only_nsfw=nsfw_only(request)`; an architecture test checks it.

## Where the filter lives
- Only the module's `selectors.py`, built on the shared visibility filter in `vault`.
  Never filter in a view, schema, template, serializer or the frontend.
- Selectors take `mode` as a keyword-only argument with no default (no global state, no
  thread-locals); Reader and assistant take none, they always answer as PUBLIC. Prefetches use the filtered queryset.
- `api.py` and `schemas.py` never touch the ORM (`.objects`, `get_object_or_404`,
  raw SQL); an architecture test enforces it.
- Services that take an id resolve it through a mode-aware selector (hidden id → 404).
- Sync, backup and indexing use the internal read scope in `vault`, never `api`/`admin`.
- Django admin opens in both modes (owner, 2026-12-23): its pages read with `request_mode(request)`, and every add or change
  page uses `StaleFormMixin`, which keeps the mode the page was made in.

## What PUBLIC mode must never expose
NSFW data must not appear in any list, detail, search, autocomplete, dedup result,
dashboard, aggregate count, thumbnail, export, RAG answer or citation, conflict, or link.
- NSFW detail returns **404**, never 403.
- Links to NSFW entries vanish: no name, count or placeholder.
- Dedup: the fixed constants "Đã có trong mục NSFW" (exact) and "Có thể trùng với
  một mục NSFW" (fuzzy), with no id, name or field.
- A normal export never holds an NSFW entry, whatever the mode; the section's own export (`…-nsfw.md`) holds only those.
- Media is served only through a mode-aware view, never as a static file.
- Caches are keyed by mode.

## URLs, browser, logs, errors
- No names in URL path, query string or `<title>`; search and dedup terms go in POST
  bodies. Logged-in responses send `Cache-Control: no-store`. Name and search inputs use
  `autocomplete="off"`.
- Model `__str__` returns the id only (Entry and child models).
- Logs carry IDs only. Never log titles, names, content, PIN, passphrase or tokens.
- Error messages never include NSFW field values; constraint errors on NSFW
  records return the fixed dedup message.

## Claude and external services
- Never read or write the real data dir (`%LOCALAPPDATA%\PersonalVault` or
  `PV_DATA_DIR`) and never run with `config.settings.prod`; the `guard_paths` hook asks
  or denies. Use dev settings and synthetic data; to try the real app, only
  `scripts\try.cmd` (`AGENTS.md` hard rule 3).
- Context7 and web searches receive only library names, versions and generic technical
  topics. Never paste owner data, record contents, data-dir paths or Ideaverse text.

## Tests (see `testing.md` and `docs/privacy.md` → How it is tested)
- Every new endpoint, search path, export or RAG source is covered by the canary scan
  (with real inputs, positive control in PRIVATE mode, differential check).
- Visibility rules get a hypothesis property test, or a test over every combination
  when the space of states is small and finite (owner, 2026-12-02).
- The `privacy-reviewer` agent reads every diff that touches selectors, API, search, export, sync or
  RAG: `/review` sends it; `/privacy-audit` only for a change outside a slice review.
