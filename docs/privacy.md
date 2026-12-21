# Privacy design

Requirements and the threat model: [PROJECT-BRIEF.md §4](PROJECT-BRIEF.md). Coding rules:
[.claude/rules/privacy.md](../.claude/rules/privacy.md). This file explains how the
requirements are implemented. Changing it needs the owner's approval (the additions from
the Phase 1 privacy review were approved on 2026-11-25).

## Threat model in one line

PRIVATE means "someone looking at the screen must not see it". Both machines hold all
data; privacy is a **display mode**, not encryption at rest.

## Effective sensitivity of a record

Resolved in one place (`apps/vault/sensitivity.py`), in this order:

1. `nsfw` is set → PRIVATE.
2. The entry's kind is not registered on this machine → PRIVATE (see below).
3. The record has a sensitivity override → that value. A PUBLIC override counts only
   where the module's pin rule allows it, else PRIVATE: "Chính tôi" (people) can
   never be pinned PUBLIC (owner, 2026-11-27).
4. The module's default (brief §6.1) → that value.
5. Nothing applies → PRIVATE (fail-closed).

A child record (ledger line, decision history row) has its owner entry's sensitivity.
Media follows its owner record; unattached media is PRIVATE. An image may also be
marked Riêng tư, which hides it even when its entry is PUBLIC (owner, 2026-12-14;
[modules/media.md](modules/media.md)).

Fail-closed also covers sources that are not plain entries:

- An entry whose `kind` this machine does not know (synced from a machine running newer
  code) is PRIVATE, even with a PUBLIC override: the newer machine may have rules for it
  that this one does not know.
- A Reader folder or external markdown source without a configured sensitivity is
  PRIVATE; tree and file names are filtered like content.

One owner-approved exception (2026-11-26): the reference lists (countries, languages,
currencies) are public standards with no sensitivity, and the names and "thường dùng"
marks the owner edits there show in both modes; the admin form says so
([modules/vault.md](modules/vault.md) → Slice 8 → Privacy). Rows the owner adds to them
(Phase 6) are owner data and get a sensitivity rule then. The official list of
provinces and wards (owner, 2026-12-14, [modules/location.md](modules/location.md)) is
public the same way and cannot be edited at all, so its selectors take no `mode`
(`OFFICIAL_UNIT_SELECTORS` in the architecture test); a place's own ward, province and
coordinates still follow the place's sensitivity.

**Derived data** (search rows, RAG chunks, export rows, backlinks, collection counts,
wikilink expansion, deterministic lookups) takes the **most restrictive** sensitivity of
every record it draws from. A row that links two entries (a relationship, a credit) is
visible only if both ends are. Prefetches use the same filter
(`Prefetch(queryset=visible(...))`).

## Privacy mode of a request

```mermaid
stateDiagram-v2
  [*] --> PUBLIC: app opens / login
  PUBLIC --> PRIVATE: correct 6-digit PIN
  PRIVATE --> PUBLIC: lock shortcut
  PRIVATE --> PUBLIC: 10 min without user action
  PRIVATE --> PUBLIC: app process restarts
  PRIVATE --> PUBLIC: logout / session lost
```

- Stored in the Django session as `unlocked_at` plus the time of the last user action.
  No login profiles, no session epochs (lesson from the old repo's ADR-0029).
- PRIVATE holds only if the session carries the id of the running process (random, made
  once per start, stored at unlock), so reopening the app always starts in PUBLIC even with
  an old session cookie or a clock that was moved back (2026-12-21).
- Only user-initiated requests refresh the 10-minute timer. Polling endpoints (sync
  status, job progress) are marked passive and never refresh it.
- A small helper turns the request into `PrivacyMode.PUBLIC | PrivacyMode.PRIVATE`.
  Missing, malformed or expired values give PUBLIC.
- The PIN is hashed with Argon2, separate from the login password, with an attempt limit.

## Where filtering happens

Only in selectors. Each app's `selectors.py` starts every query from the shared
visibility filter in `vault`, which takes the mode as a keyword-only argument with no
default:

- PUBLIC → only entries whose effective sensitivity is PUBLIC.
- PRIVATE → all entries.
- The trash listing applies the same filter on top of "in trash".

Consequences that follow from "only selectors": counts, dashboards, exports and search
results are computed from filtered querysets; a PRIVATE detail is "not found" (404).

Special cases handled in their own selector or service:

- **Links** from a PUBLIC entry to a PRIVATE one are dropped, with no count or marker.
- **Dedup** in PUBLIC mode: an exact match on a PRIVATE name returns only the fixed
  message "Đã có trong mục riêng tư" (one constant); a fuzzy match returns only "Có thể
  trùng với một mục riêng tư". Neither carries an id, name or field. The same exact
  message answers a PUBLIC-mode upload of a picture already on the entry as a Riêng tư
  image ([media](modules/media.md) → Rules).
- **RAG** stores the effective sensitivity on every chunk; PUBLIC mode retrieves only
  PUBLIC chunks. A sensitivity change, local or synced, re-flags the chunks and search
  rows through the same service.
- **Writes in PUBLIC mode**: a service that takes an id resolves it through a
  mode-aware selector, so a hidden id gives the same 404 as a missing one. Options such
  as `include_private` work only in PRIVATE mode. Constraint and validation errors that
  hit a PRIVATE record return the fixed private-entry message. A write never leaves its
  record PRIVATE in PUBLIC mode (refused and rolled back), with one exception the owner
  approved (2026-11-26): changing sensitivity toward **hiding** is allowed in PUBLIC mode
  ("hide this now") and answers a bare 204; showing or pinning PUBLIC needs PRIVATE mode
  ([modules/vault.md](modules/vault.md) → Phase 3 — writes on any entry). And one
  (owner, 2026-11-27): purging a PUBLIC entry from the trash deletes its links (a
  relationship, later a credit), including those to hidden entries, with the same answer
  as when there are none; refusing would tell that a hidden link exists. Sync stays
  right: the purge's tombstone removes the same links on the other machine. The same
  holds for an entry's Riêng tư images (Claude, 2026-12-14, media slice: rows owned
  by the entry, removed with it).
- **Sync, backup and indexing** need every row (trash, tombstones, PRIVATE). Sync and
  indexing read through an internal scope in `vault` that `api` and `admin` cannot
  import directly (import-linter; the sync conflict page reaches it only through a
  PRIVATE-only selector); a backup copies the whole database file and leaves the
  machine only sealed. Sync apply writes through `vault.replica`, which only the apply may
  import. A conflict where either version is PRIVATE is hidden in PUBLIC mode, including
  from counts. A hide wins at once (owner, 2026-12-01): when the other machine's version
  of an entry waiting in a conflict is PRIVATE (or NSFW) and this machine's is PUBLIC,
  this machine's entry becomes PRIVATE (and NSFW) straight away; the rest of the
  conflict waits for the owner ([modules/sync.md](modules/sync.md) → Slice 4). The
  hides of a received bundle apply as soon as it is received, before it is applied,
  and a local unhide cannot undo them until it is applied: it is refused with a fixed
  message (Slices 6–7). Giving up a bundle never drops its hides: they move to the
  bundle that gives it up and stay enforced until that one applies (Slice 8).
- **Media and thumbnails** are served only by a mode-aware view, never by whitenoise or
  a guessable static path. Decrypted PRIVATE thumbnails are not written to disk where
  Explorer, Photos or Windows Search can show them.
- **Caches** (dashboard, RAG answers) are keyed by mode.
- **Model `__str__`** returns the id only, for every Entry and child model and for tags
  and tag groups (test-enforced); display names come from selectors. Admin logs therefore
  store ids. The reference lists (public standards) show their name.
- **Logs** carry IDs only; `django.db.backends` stays at WARNING so SQL parameters are
  never printed.

## Django admin

Admin is the only UI until Phase 9 and reads models directly, so it is a **PRIVATE-mode
tool**: in PUBLIC mode every admin page redirects to the PIN screen. This avoids a
mode-aware admin for every model. Admin search keeps name fields out of `search_fields`
where a dedicated search/dedup endpoint exists.

## Browser-side rules

The screen and the browser's memory are part of the threat model:

- No names in the URL path, query string or page `<title>`. Search and dedup terms go
  in a POST body.
- Logged-in responses send `Cache-Control: no-store`, so Back after locking does not
  show a PRIVATE page.
- Name and search inputs use `autocomplete="off"`.
- When the lock fires (shortcut or idle timer), the UI blanks or reloads the page
  (Phase 9); the server-side lock alone leaves the old page on screen.
- Rendered markdown drops remote image sources (`nh3` allow-list), so viewing a note
  never contacts a third-party host.

## How it is tested

- **Canary scan** (`backend/tests/`, built in Phase 2 slice 3):
  - The synthetic vault is built once per test process inside a transaction that always
    rolls back; each probe then gets its own savepoint, drive folder and copies of the
    in-memory state (2026-12-21, for speed; `test_canary.py` proves the isolation).
  - The test factory puts `CANARY-PRIVATE` into every record whose effective sensitivity
    is PRIVATE, covering every resolution path (NSFW, override, module default, child
    records, unattached media).
  - In PUBLIC mode it calls every registered endpoint with real inputs: detail with the
    PRIVATE UUID, search and dedup with the PRIVATE name, POST endpoints with bodies.
    URL patterns that are neither scanned nor allow-listed fail the test.
  - It asserts that no body or header contains the canary or a PRIVATE UUID, that no log
    line contains the canary (logs may carry ids, AGENTS.md hard rule 2; Django echoes the
    requested path), and that a PRIVATE detail response equals the one for a random UUID.
  - Differential check: PUBLIC responses are identical with and without the PRIVATE
    fixtures, which catches counts, totals, order and error answers. A probe may leave out
    named keys with a reason next to it (the request's own time; dedup's by-design private
    flags).
  - Positive control: in PRIVATE mode the same scan finds the canary on every data
    endpoint, so the test cannot pass by testing nothing.
  - It runs under five session states: none, garbage, expired, unlocked before a
    restart, PUBLIC. The full matrix (every name, ids also in bodies) runs in the PUBLIC
    state: a probe sends every id of the records its route reads (every PRIVATE variant)
    plus one PRIVATE id of every other kind and the unknown id, and a probe without a
    target sends every id (2026-11-27, so the scan grows per module, not per module
    squared). The other states, which differ only in how `users` decides the mode
    (test-enforced), run one PRIVATE id per role (live entry, trashed entry, name, tag,
    every entry type and child model, plus every model the probe's route reads) plus the
    unknown id, and one name, per probe.
  - It looks for PRIVATE text in every form: the canary as written and normalised,
    PRIVATE aliases without the canary, JSON with and without `\uXXXX` escapes. Write
    probes run in a rolled-back savepoint, and any change to a row that belongs to a
    PRIVATE entry (in any app) is a leak.
  - A probe whose answer repeats its own input (the quick check's prefill) has only the
    prefill values read from that input blanked before the search; every other field is
    searched as is, so a leaked match is still found.
  - RAG uses a fake LLM adapter that echoes its retrieved context.
- **Property tests** (hypothesis) for the sensitivity resolution and the visibility
  filter.
- **Architecture tests**: no ORM access in `api.py`/`schemas.py`; no `__str__` other
  than the id on Entry and child models; selectors take `mode` keyword-only.
- **Review**: `/privacy-audit` and the `privacy-reviewer` agent on any diff that touches
  selectors, API, search, export, sync or RAG.
