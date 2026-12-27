# Roadmap

Phases come from [PROJECT-BRIEF.md §14](PROJECT-BRIEF.md); this file splits them into
slices. Each slice ends with something usable (at least through Django admin). Current
position: [PROGRESS.md](PROGRESS.md). Slices of later phases are a first cut and are
refined when the phase starts.

## Phase 1 — repo, harness, docs, skeleton
Tools · git and GitHub · harness · docs and ADRs · Django skeleton with `check.py` and CI.

## Phase 2 — foundation (`users`, `vault`)
1. **Login**: username + password (Argon2), session cookie settings, failed-login limit,
   admin login works.
2. **Privacy mode**: PIN set/verify (hashed, attempt limit), `unlocked_at` + last user
   action, process-start check, passive (polling) requests, 10-minute auto-lock, lock
   endpoint; `PrivacyMode` helper (unknown → PUBLIC); admin redirects to the PIN screen
   in PUBLIC mode; `Cache-Control: no-store` middleware.
3. **Entry core and canary harness**: `Entry` fields (kind, sensitivity override, nsfw,
   rating, favourite, timestamps, rev), effective sensitivity resolution (unknown kind →
   PRIVATE), shared visibility filter, property tests; canary
   factory and endpoint scan as specified in `docs/privacy.md`; architecture tests for
   id-only `__str__` and keyword-only `mode`.
4. **Names and dedup**: `EntryName`, normalisation, exact match, FTS5 fuzzy match,
   POST-only dedup endpoint, fixed private-entry messages.
5. **Tags**: `Tag`, `EntryTag`, tag groups, tag filter in selectors.
6. **Trash**: soft delete, restore, hard delete from trash (filtered by mode).
7. **Search**: FTS5 index maintained by services (derived-data sensitivity), search
   selector, POST-only search endpoint; internal read scope for indexing (moved here
   from slice 3, its first user).
8. **Reference data**: countries, languages, currencies with a seed command.

## Phase 3 — fiction and film
1. `Work` base contract and `fiction` (model, services, selectors, API, admin) in one
   slice, so it ends usable (owner, 2026-11-26).
2. `film`: same on `Work`, with a style (người đóng, animation), an episode list with
   watched marks, director and cast as free text until Phase 4 (owner, 2026-11-26).
3. `portability` export: one markdown file per module, PUBLIC only by default.

## Phase 4 — people and accounts
1. `Person` (including "me", PRIVATE) and `Relationship`.
2. `Account` with platforms (seeded list, owner can add), identity rules, names.
3. Follow decision log (decision, short history, reason, where seen).
4. Quick check: paste an ID or name → decision badge or a prefilled "Add".
5. Link fiction/film creators and cast to `Person`; the "Chuyển thể từ" link from a
   film to its source story (a live action, owner 2026-11-27), hidden when either end
   is hidden.

## Phase 5 — sync and backup
1. Outbox written by every service; `rev` per write.
2. Bundle format and encryption (age passphrase, keyring).
3. Push and pull through the Drive folder; applied-bundle tracking.
4. Apply received bundles; conflict queue; automatic sync.
5. Conflict resolution in admin (keep this machine's version or take the other's).
6. Daily encrypted backup with retention; restore command; restore test.
7. The open items of the slice 6 review, the restore bug first (owner, 2026-12-09).
8. A bundle of the other machine lost for good (missing, damaged or refused): the
   waiting machine asks, the writer sends again, both give it up (owner, 2026-12-08).
9. Restoring past an own lost bundle (owner, 2026-12-08).
10. Real run between the two machines. Deferred until the desktop is set up; the Phase 5
    review and Phase 6 go first (owner, 2026-12-09).

## Phase 6 — finance
1. Wallets (in the reference currencies) and categories.
   Then **1b**: every message the owner reads in Vietnamese, in the modules built
   before finance (vault, users, fiction, film, people, portability, sync; owner,
   2026-12-13).
2. Ledger entries (income, expense, transfer with exchange rate); balance = opening
   balance + posted entries.
3. Monthly report.

## Phase 7 — remaining modules and import
Order (owner, 2026-12-13): small modules first, media before the module that needs
photos, import last so one design covers every module (no data to move from the old
system, brief §7).
1. `knowledge`: notes (title, markdown body, tags), search, dedup, export.
2. `collection`: ordered lists of entries of any kind; an item the request may not see
   is left out, with no count or placeholder.
3. `media`: images attached to an entry (poster, avatar, place photo) in the Drive media
   folder, every file encrypted, served only by a mode-aware view (`media.md`).
4. `location`: places with address, coordinates, type, rating and photos.
5. `feed`: RSS/Atom sources fetched through an adapter (feedparser), read and save
   articles; needs the owner's sources (brief §16 #2).
6. `portability` import 1: CSV/JSON templates per module, preview → dedup → write,
   errors per row, nothing written on an error.
7. `portability` import 2: structured `.md` (frontmatter and sections), unknown
   frontmatter kept.

## Phase 8 — Reader and RAG
1. Shared markdown parser (markdown-it-py) and vault index; broken links in admin.
2. `reader`: HTML (nh3), tree, wikilinks, callouts, tables, math and mermaid markup, TOC,
   backlinks, hover preview (search moved to slice 3).
3. `assistant` indexing: chunks with sensitivity, embeddings in SQLite, BM25 + vector; Reader
   search on the same chunk index (Ideaverse pages).
4. Stories, films and places in the chunk index; their chunks re-flagged when an entry's
   sensitivity changes, locally or by sync.
5. Deterministic lookups (first chapter appearance, character info).
6. Answer job with progress, citations that open the Reader at the heading.
7. Evaluation set (20–30 Vietnamese questions) and model choice.

## Phase 9 — UI
A Windows desktop app (owner, 2026-12-01): the React UI in a native window
([PROJECT-BRIEF.md §9](PROJECT-BRIEF.md)). First: 2–3 design directions for the owner to
pick, then clickable HTML mockups of the main flows on made-up data (add a story, search, open the NSFW section,
settle a conflict), changed until the owner likes them, before any React code (2026-12-24). React + Vite + TypeScript + Tailwind + shadcn/ui: window and privacy-mode control,
update check, sync status and the close-time reminder, poster cards and filters, quick dedup box,
Reader, conflict screen, dashboard with charts, Playwright flows. The first slice that
writes adds the stale check to the API: an edit sends the `rev` it saw
([vault.md](modules/vault.md) → A form opened before a change).

## Phase 10 — extensions
Built before Phase 9 (owner, 2026-12-27; [before-ui.md](plans/before-ui.md)).
`journal`, `music`, `shopping`, `software`, `vocabulary`.
