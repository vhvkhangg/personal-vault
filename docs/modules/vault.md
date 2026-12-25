# Vault (`vault`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). The shared core every module builds
on ([ADR-0004](../adr/0004-entry-base-table.md), [data-model.md](../data-model.md)).
Privacy rules it implements: [privacy.md](../privacy.md).

## Purpose
One `Entry` row behind every main record (story, film, account, wallet…), carrying what
all modules share, plus the one visibility filter that decides what PUBLIC mode may see,
and the canary test that proves no endpoint leaks an NSFW entry.

---

## Slice 3 — Entry core and canary harness

### What the owner gets
Nothing new on screen yet: no module stores entries until Phase 3. What this slice
delivers is the guarantee every later module relies on, tested before any real data
exists: NSFW entries cannot appear in PUBLIC mode through any endpoint, and every new
endpoint is scanned automatically.

### Data — new fields on `Entry`
| Field | Type | Notes |
|:---|:---|:---|
| `kind` | text, indexed | `"<app_label>.<model>"` of the child, set by the child's create service |
| `nsfw` | bool, default false | The only mark that hides an entry ([privacy.md](../privacy.md)) |
| `rating` | small int 1–10, null | Null = not rated. Database check constraint |
| `favorite` | bool, default false | |
| `rev` | UUID | UUIDv7, new on every write (sync revision, ADR-0003) |
| `created_at`, `updated_at` | exist | From now on set by services through the clock adapter |

### Kinds registry (Registry pattern)
`vault.kinds.register(kind, *, can_be_nsfw=False)` is called by each module in its
`AppConfig.ready()`; true for stories, films, people and accounts. Registering the same rule twice is harmless; a different
rule for the same kind is an error. Subclassing `apps.vault.models.Entry` and importing
`apps.vault.kinds` are the two named exceptions to the cross-app import rule (ADR-0005).

### The filter
`vault.selectors.visible(queryset, *, mode)`: PRIVATE mode returns the queryset unchanged; PUBLIC mode keeps only rows
with `nsfw=False`, so counts and pagination are filtered too. Works on `Entry` and on every child model.
`visible_children(queryset, *, mode, owner="entry")` filters child records through their owner. An unregistered kind
is not hidden by itself.

### Use cases (services)
- `save_with_stamp(entry, *, now, fields)`: saves the changed fields plus `updated_at`
  and a new `rev`; every write service of every module saves through it, so no write can
  skip the sync revision or its outbox row ([sync.md](sync.md) → Slice 1).
- `set_nsfw(entry_id, *, mode, nsfw, now)` (PIN needed both ways; setting it only for the kinds that can have it; modules act on it through `mark_hooks`), `set_rating(...)`,
  `set_favorite(...)`: resolve the id through `visible(..., mode=mode)` first, so a
  hidden id raises `EntryNotFound` exactly like a missing one.

### API (read only in this slice)
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/entries` | Paginated list, only NSFW entries under `/api/nsfw/`: `id`, `kind`, `rating`, `favorite`, `nsfw` |
| GET | `/api/entries/{id}` | One entry; 404 if missing **or** hidden (one exception handler in `config/api.py` maps `EntryNotFound`) |

Writes through the API arrived with the first module: see "Phase 3 — writes on any
entry" below.

### Canary harness (`backend/tests/canary/`)
- **Factory**: creates one NSFW entry of each kind that can be, live and in the trash; every text field of it and of
  its child records gets `CANARY-PRIVATE`. Everything else is a normal fixture.
- **Probes**: one file lists, for every (method, path) — API operations from the OpenAPI
  schema, other pages from the URL resolver — how to call it: path with `{id}`, JSON body
  with `{name}` (replaced by each NSFW name), and a required `returns_data`. An
  endpoint with no probe and no allow-list reason fails the test, so a new endpoint or a
  new method cannot be forgotten. Admin URLs are allow-listed: they are PRIVATE-only and
  their gate is tested in `users`; the admin gate redirect may carry a UUID.
- **Checks in PUBLIC mode**, under four session states set before every request (none,
  garbage, idle-expired, logged-in PUBLIC): no header, cookie or body contains the canary
  or an NSFW UUID; no log line contains the canary (ids are allowed, hard rule 2); an
  NSFW detail answers exactly like an unknown id; data endpoints answer identically
  with and without the NSFW fixtures (catches counts and totals).
- **Positive control**: in PRIVATE mode the same scan finds the canary on every data
  endpoint, so the test cannot pass by testing nothing.
- **Self-test**: deliberately leaky endpoints, mounted only in test settings, must be
  caught: a detail without the filter (canary and hidden-vs-unknown checks) and a count
  of all rows (differential check).
- **Links between entries** (credits, relationships, an account's person, a film's
  source) are covered by the `people` fixtures: a link row shows only when both ends
  are visible (`visible_links`).

### Architecture tests
- Entry and child models return only the id from `__str__`.
- Every function in a `selectors.py` takes `mode` keyword-only with no default
  (`users` exempt: machine-local, no vault data).

### Deferred
The internal read scope for sync, backup and indexing (privacy.md) arrives with its
first user (search index, slice 7) together with the import-linter rule that keeps
`api` and `admin` away from it.

Decisions (owner, 2026-11-25): rating 1–10, favourite yes/no, no visible feature in this
slice, internal read scope deferred, read-only API.

---

## Slice 4 — Names and dedup

### What the owner gets
- Every entry can have several names: the main one, names in other languages, aliases.
- A dedup check (kiểm trùng): type a name in Vietnamese, Chinese or English and see
  whether it is already in the vault — **"đã có"** for an exact match, **"có thể trùng"**
  for similar names. Usable now through the API page `/api/docs` (logged in; answers
  follow the current privacy mode); the quick-check box in the UI comes in Phase 9, and
  modules call it when adding a record (Phase 3).

### Data — `EntryName` (child record of `Entry`)
| Field | Type | Notes |
|:---|:---|:---|
| `id` | UUID | UUIDv7 |
| `entry` | FK → `Entry`, `related_name="names"` | Deleted with the entry |
| `text` | text ≤ 500 | As typed, stored NFC |
| `language` | `vi` / `zh` / `en` / `ja` / `ko` / `other` | |
| `normalized` | text, indexed | See below; what matching uses |
| `is_primary` | bool | Exactly one primary name per entry that has names (DB constraint) |

Unique per entry: the same normalized name cannot be added twice to one entry. Names
are hidden with their entry (they are child records), and a name change is an
entry write (`save_with_stamp`: new `rev` for sync).

### Normalisation (`shared/text.py`, pure function)
NFC → case-folded → invisible characters removed (Unicode C*: zero-width spaces, soft
hyphens, control characters) → punctuation and symbols removed (P*, S*, which covers
Chinese full-width punctuation) → whitespace collapsed → NFC again. A name must keep at
least one letter or digit and be at most 500 characters. Vietnamese diacritics
stay (owner: no accent-free search). No simplified ↔ traditional Chinese conversion
(brief).

### Matching
- **Exact**: same `normalized` value.
- **Similar** (FTS5, kept in step with `EntryName` by the services in the same
  transaction):
  - words (`unicode61`, diacritics kept) for Vietnamese and Latin-script names: names
    sharing words with the query;
  - `trigram` for Chinese, Japanese and Korean: names containing the query (or
    contained in it); a query shorter than 3 characters uses a plain substring match,
    because trigram needs 3.
  - Top **5** similar names, one per entry, entries already matched exactly excluded.
  - Candidates are filtered by kind and visibility **before** they are ranked or cut,
    and the rank uses only the query and the name (shared words, or containment for
    CJK, then length difference) — never statistics of other rows such as BM25 — so
    NSFW names cannot change which visible names are shown or their order.
  - A database trigger removes a name's index rows whenever the name row is deleted,
    including when its entry is deleted.
- **Scope**: by default within the same kind (a story is checked against stories); the
  caller may ask for all kinds. A service caller may limit the PUBLIC-mode flags to a
  set of entries (`hidden_among`, used by the people quick check for accounts); the API
  cannot.

### Privacy (docs/privacy.md → Dedup)
- Matches are filtered by the entry's visibility in the request's mode.
- In PUBLIC mode, when a match exists only among hidden entries, the answer says only
  `nsfw_exact: true` with the fixed text "Đã có trong mục NSFW", or
  `nsfw_similar: true` with "Có thể trùng với một mục NSFW": no id, name, kind or
  count. The flags are computed over every kind, so asking kind by kind cannot reveal
  the hidden entry's kind. This reveals that *some* NSFW entry has that name, which the brief accepts
  (§4.3) so the owner does not add a duplicate.
- The term travels only in a POST body; it is never logged.

### Use cases (services)
`add_name(entry_id, *, mode, text, language, primary, now)`, `remove_name(name_id, *,
mode, now)`, `set_primary_name(name_id, *, mode, now)`. Ids resolve through the mode, so
a hidden entry's names cannot be changed in PUBLIC mode. Write API comes with Phase 3.

### Reads and API
| Method | Path | Purpose |
|:---|:---|:---|
| POST | `/api/dedup` | Body `{text, kind}` or `{text, all_kinds: true}` (exactly one) → `{exact: [...], similar: [...], nsfw_exact, nsfw_similar, message?}`; each match is `{entry_id, kind, name, language}` |
| GET | `/api/entries/{id}/names` | The entry's names (404 if hidden or missing) |
`EntryOut` gains `name` (the primary name, or empty).

### Canary
- NSFW fixtures get names that contain the canary; the dedup probe posts every
  NSFW name (`{name}` placeholder) and checks no canary or NSFW id comes back.
- NSFW fixtures have distinct names plus Chinese aliases of 2 and 4 characters; the
  dedup probes post each of them, once with `all_kinds` and once with a `kind`.
- The differential check covers dedup with only the approved flags removed
  (`nsfw_exact`, `nsfw_similar`, `message`); the match lists must be identical
  with and without the NSFW fixtures. A hypothesis property test checks the same
  rule on random data.

### Tests (written first)
Normalisation (property tests: idempotent, case- and punctuation-insensitive, keeps
diacritics); exact and similar matching in Vietnamese, English, Chinese (2- and 3+-char
queries) and a Korean name; one primary name per entry; FTS rows follow add/remove/
entry delete; PUBLIC-mode answers for hidden matches; canary over dedup and names.

Migration 0005 rebuilds the name index from `vault_entryname` (a data migration on
derived rows only; owner approved after the fact, 2026-11-25).

### Deferred
Index rows are added only by `add_name` and removed by a trigger. A future path that
inserts or renames names elsewhere (sync apply in Phase 5, an edit API) must index
through the same function or add INSERT/UPDATE triggers in the same change.

Decisions (owner, 2026-11-25): dedup within the given kind or `all_kinds`; languages
vi/zh/en/ja/ko/other; short CJK queries by substring; top 5 similar; write API in
Phase 3; migration 0005 approved after the fact.

---

## Slice 5 — Tags

### What the owner gets
- Tags arranged in groups, for example **Kết thúc** (HE, BE, OE), **Cặp đôi** (1v1),
  **Bối cảnh** (Cổ Trang, Hiện Đại), **Thể loại**. A question like "truyện HE, 1v1,
  cổ trang" becomes "entries that have all three tags".
- Manage groups and tags in Django admin: create, rename, delete.
- Filter the entry list by tags through the API; the UI comes in Phase 9, and modules
  tag their records when they create them (Phase 3).

### Data
| Model | Fields | Notes |
|:---|:---|:---|
| `TagGroup` | `id` UUIDv7, `name` ≤ 100, `normalized` (unique), `single_choice` bool, `position` int | Order of groups in lists. `single_choice`: an entry has at most one tag of the group (Kết thúc) |
| `Tag` | `id` UUIDv7, `group` FK, `name` ≤ 100, `normalized` | Unique (group, normalized). Deleting a group is refused while it has tags |
| `EntryTag` | `id` UUIDv7, `entry` FK, `tag` FK | Child record of the entry; unique (entry, tag). Deleting a tag removes it from entries |

Tag names are written with the first letter of every word in capitals; the rest of
each word stays as typed (owner, 2026-11-25): "cổ trang" → "Cổ Trang", "HE" stays "HE",
"1v1" stays "1v1". Group names stay as typed. Names are compared with the dedup rules
(`shared.text`), so "1V1" and "1v1" are one tag. Tags are shared by every kind.
Adding or removing a tag on an entry is an entry write (`save_with_stamp`). Sync fields
for groups and tags come with Phase 5.

### Privacy
A tag used only on NSFW stories can say something by its name (owner's rule: only NSFW is hidden, 2026-12-22). So in PUBLIC mode:
- A tag is left out when it sits on an NSFW entry (live or in the trash) and on no visible one. A tag used nowhere shows with count 0 only while its
  name is from this machine: made here and last renamed here, or built in and renamed nowhere but here. So a new tag does not seem lost, and a name the other machine gave, perhaps for an NSFW
  entry that waits in a conflict, is left out until a visible entry uses it (owner, 2026-12-24). Counts count visible entries only. A group is left out when it has tags and all of them are; an
  empty one follows the rule of an unused tag. A group renamed on the other machine shows once a visible entry has a tag of it, and its unused tags wait with it. Known limits: a tag made here for an
  NSFW entry shows again here once no entry has it; a name of the other machine counts as from here once the owner takes that version, or edits that tag or group here.
- A left-out tag or group answers like an unknown id everywhere (filter, tagging, management). Tag ids travel in the
  query string (UUIDs only, never names).
- An entry's tags are read through its entry (hidden entry → 404).
- Groups and tags are managed without the PIN; a name already taken by a left-out one is refused with "Đã có trong mục NSFW", nothing else.

### Use cases (services)
`create_group`, `update_group`, `delete_group` (refused while it has tags),
`create_tag`, `rename_tag`, `delete_tag`, `tag_entry(entry_id, tag_id, *, mode, now)`,
`untag_entry(...)`. In a single-choice group, `tag_entry` replaces the entry's current
tag of that group. A group cannot be switched to single choice while an entry has
two or more of its tags (the owner removes the extra tags first). Admin saves and
deletes call these services (`save_model` / `delete_model`), so admin never writes
models directly.

### Reads and API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/tags` | Groups in order (PUBLIC: without those left out), each with its visible tags and counts |
| GET | `/api/entries?tags=<id>&tags=<id>` | Entries with **all** the given tags (AND), visible in this mode; ≤ 20 ids, else 422 |
| GET | `/api/entries/{id}/tags` | The entry's tags (404 if hidden or missing) |

### Seed data
A migration adds the starting groups and tags (forward only inserts and skips what
exists; reverse removes only seeded rows no entry uses; owner approved 2026-11-25):
Kết thúc (single choice: HE, BE, OE), Cặp đôi (1v1), Bối cảnh (Cổ Trang, Hiện Đại),
Thể loại (no tags yet), Khác; later "Chủ đề" (no tags, after the others; vault
`0019`, owner 2026-12-13, for notes). The seeded rows
have fixed ids, so both machines create the same rows and sync sees one "HE", not two.
`TagGroup` and `Tag` `__str__` return the id (the admin history log stores it); admin
shows names through its own labels.

### Canary
NSFW fixtures get a tag used only by NSFW entries and named with the canary; the
scan checks `/api/tags` never shows it or counts NSFW entries (differential), that
filtering by it answers like an unknown id, and the entry-tags endpoint per id.

### Tests (written first)
Normalised uniqueness; single-choice replacement; delete group refused with tags; delete
tag untags entries; AND filter; PUBLIC listing hides NSFW-only tags, shows unused ones and counts only
visible entries; hidden entry's tags 404; admin goes through services; hypothesis
property: the PUBLIC tag counts equal the counts after deleting hidden entries.

Decisions (owner, 2026-11-25): tags only NSFW entries use are hidden in PUBLIC mode; seed data as
above (no "NP"); Kết thúc single choice; AND filter; tags shared by every kind; delete
rules as above; tag names in word capitals. Unused tags show and are usable without the PIN
(2026-12-22, with the NSFW-only rule).

---

## Slice 6 — Trash

### What the owner gets
- Deleting an entry moves it to the trash (Thùng rác). It disappears from every list,
  detail, count and tag list, and can be restored with its names and tags.
- Dedup still checks the trash: adding a name that a trashed entry has says so, so the
  owner restores it instead of entering it twice.
- The trash lists deleted entries, newest deletion first. From there an entry is restored
  or deleted for good (Xóa vĩnh viễn), one at a time or all at once (Dọn thùng rác).
- Trash endpoints in the API now (they work for every kind); module write endpoints
  stay in Phase 3. The UI comes in Phase 9.

### Data — new field on `Entry`
| Field | Type | Notes |
|:---|:---|:---|
| `deleted_at` | datetime, null, indexed | Set when moved to trash; null = live |

Additive nullable column: a plain schema migration, no data migration. Child records
(names, tags, module children) stay attached while the entry is in the trash.

### One filter, two scopes
`visible(qs, *, mode)` keeps its name and gains the rule "not in trash", so every existing
selector (entries, names, dedup, tags, counts) drops trashed entries with no change of its
own, and every later module gets it for free. A new `in_trash(qs, *, mode)` applies the
same NSFW filter to trashed entries only; it is the trash selectors' only source.
`visible_children` follows `visible`. Sync, backup and indexing keep reading every row
through the internal scope (slice 7, docs/privacy.md).

Consequences:
- A trashed entry gives 404 at `/api/entries/{id}` and its sub-paths, in both modes.
- A trashed entry is read-only: every write service resolves ids through `get_entry`,
  which no longer finds it. Restore first, then edit.
- Tag counts, the PUBLIC tag and group lists, and the tag filter ignore trashed entries.
- Dedup is the one reader of both scopes: live matches as today, plus trashed matches
  visible in the mode, returned with `in_trash: true` (id and name, so the UI can offer
  Restore). A trashed NSFW match in PUBLIC mode gives the existing fixed dedup
  message, exactly as a live one does.

### Use cases (services)
| Service | Resolves the id through | Effect |
|:---|:---|:---|
| `trash_entry(entry_id, *, mode, now)` | `get_entry` (live, mode-aware) | `deleted_at = now`, stamped |
| `restore_entry(entry_id, *, mode, now)` | `get_trashed_entry` (trash, mode-aware) | `deleted_at = null`, stamped |
| `purge_entry(entry_id, *, mode)` | `get_trashed_entry` | Hard delete; children cascade, the FTS trigger cleans the name index |
| `empty_trash(*, mode)` | `in_trash` | Purges every trashed entry this mode can see |

A module may refuse trashing and purging its own entries (`vault/delete_guards.py`, a
registry by kind, 2026-12-21; wallets with entries, `finance.md`): the service raises the
module's error, and `empty_trash` skips the entry.

Only a trashed entry can be purged; a live one gives 404. In PUBLIC mode a hidden
entry, live or trashed, gives the same 404 as a missing one, and `empty_trash` leaves
NSFW trashed entries untouched without saying they exist. A purge records a sync
tombstone in the outbox ([sync.md](sync.md) → Slice 1).

### Reads and API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/trash` | Trashed entries visible in this mode, newest deletion first, paginated |
| POST | `/api/entries/{id}/trash` | Move to trash (404 if hidden, missing or already trashed) |
| POST | `/api/trash/{id}/restore` | Restore (404 if hidden, missing or not trashed) |
| DELETE | `/api/trash/{id}` | Delete for good (404 likewise); 204 |
| POST | `/api/trash/empty` | Delete for good every trashed entry visible in this mode; 204, no count |

Trash items use `EntryOut` plus `deleted_at`. All writes need the session and CSRF, like
every API call (config/api.py).

### Privacy
- The trash list is filtered like every list: PUBLIC mode sees only PUBLIC trashed
  entries, and its count and pagination count only those.
- Moving an NSFW entry to the trash never makes it visible anywhere, and restoring
  it leaves its NSFW mark as it was.
- `empty_trash` answers 204 with no count, so PUBLIC mode cannot learn how many NSFW
  entries are in the trash.

### Canary
- The factory trashes one PUBLIC and one NSFW story (both with names and tags); the
  scan checks `/api/trash` never shows the NSFW one, and the differential check
  confirms trashed NSFW entries change no PUBLIC answer.
- Write probes (trash, restore, purge, empty) are new to the scan: each runs inside a
  savepoint that is rolled back, so the fixtures stay the same for the next probe. A
  hidden id must answer exactly like an unknown id.

### Tests (written first)
Trash hides an entry from lists, detail, names and tag counts; dedup finds trashed
matches marked `in_trash`, and an NSFW one only as the fixed message; restore brings it
back with names, tags and NSFW mark unchanged; a trashed entry cannot be edited;
purge only from the trash, cascades children and clears the name index; empty trash in
PUBLIC mode leaves NSFW trashed entries; hidden id → 404 for every service and
endpoint; migration forward and backward; hypothesis property: for any mix of live and
trashed entries, `visible` ∪ `in_trash` in a mode equals the mode's NSFW filter,
and the two never overlap.

### Deferred
- Trash for child records on their own (an episode, a name): they are edited or removed
  through their entry, not trashed (YAGNI until a module needs it).
- Automatic emptying after a number of days: not planned; the owner empties the trash
  by hand. Purge is the only way data leaves the trash.

Decisions (owner, 2026-11-25): dedup also checks the trash; no automatic emptying;
hard delete allowed in PUBLIC mode for entries that mode can see; trash API in this
slice; no separate trash for child records.

---

## Slice 7 — Search

### What the owner gets
- **Global search** (the header in the UI): every module at once, results grouped by
  module ("Truyện (3) · Phim (2)"), at most 50 results across all groups.
- **Module search** (inside each module's screens): one module, a page of results at a
  time, at most 100 in all. Both narrow by tags too ("cổ trang" among stories tagged HE).
  From Phase 3 a module adds its own filters (year, status) on top of the same search.
- In this slice an entry's searchable text is its names (every language, aliases) and
  its tag names. Modules add their own text in later phases (a story's summary, a film's
  notes) by registering a search source; nothing in `vault` changes for that.
- Diacritics matter, as in dedup (brief §8: no accent-free search). Chinese, Japanese
  and Korean match by substring.
- Both come from one search selector, so privacy and ranking are the same everywhere.
  The UI comes in Phase 9.

### Index (one search document per entry)
Two FTS5 tables, `vault_search_words` (`unicode61`, diacritics kept) and
`vault_search_trigram` (`trigram`), one row per entry: `names` (all its names,
normalized), `other` (tag names and module text, normalized) and `entry_id`
(unindexed). A plain table maps each entry to the rowid of its FTS rows, so updates and
deletes never scan the FTS tables.
The rows hold no NSFW mark: every search reads them only as candidate ids and filters
those through `visible`, so an NSFW mark, a trash move or a restore needs no
re-flagging. A database trigger removes an entry's rows when the entry is purged, as for
names (slice 4).

### Keeping the index in step (one place)
- `index_entry(entry_id)` rebuilds that entry's document from the search sources and
  replaces its rows. `save_with_stamp`, which every entry write already goes through,
  calls it, so adding a name, tagging, rating or trashing re-indexes with no extra code.
  Module create services (Phase 3) call it once after creating the entry.
- Renaming a tag changes the text of every entry that has it: `rename_tag` re-indexes
  them (no stamp: the entries themselves did not change, so sync sees no write).
- `manage.py rebuild_search_index` rebuilds every document. It is for development and
  for after a change to the indexing rules; the migration creates empty tables, and there
  are no entries to back-fill before Phase 3 (no data migration).

### Search sources (Registry pattern)
`vault.search_sources.register(kind, source)`: a source takes an entry and returns its
extra text, read only from that entry's own records, never from linked entries (the
document is hidden only with its entry; derived-data rule). The vault's own sources (names, tag names) apply to every kind. Adding a
module's text is one `register` call in its `AppConfig.ready()`.

### Internal read scope (privacy.md → Sync, backup and indexing)
`vault.internal` holds the reads that must see every row (NSFW and trashed): the
indexer and sync use it. An import-linter allow-list (`pyproject.toml`) lets only
`vault.indexing`, `vault.replica` and `sync.records` import it directly; selectors,
endpoints and every other module are refused, so nothing it reads can reach a PUBLIC
response (the conflict page reaches `sync.records` only through a PRIVATE-only selector).

### Matching and ranking
- Words: every word of the query must appear (AND); the last word may be unfinished
  ("đấu ph" finds "Đấu Phá…"), for search as you type. CJK: substring, as in dedup.
- Candidates are filtered by `visible` (mode, live only), module and tags **before** they
  are ranked or cut, and the score uses only the query and the entry's own text, never
  FTS5 `bm25` or any statistic over other rows (the slice 4 lesson: NSFW rows must
  not change which PUBLIC results appear or their order).
- Order: a name equal to the query, then all words in one name, then all words found
  only across names and other text; ties by most recently updated, then id.
- Global search takes the best 50 over every module, then groups them: groups in the
  order of their best result, results in rank order inside a group.
- Module search keeps the best 100 of that module; the client asks for a page
  (`limit`, default 20, at most 100; `offset`).
- Both answers carry `more: true` when more matches exist than the cap, so the UI can
  say "Còn kết quả khác, hãy gõ cụ thể hơn". `more` and every count are computed over
  the entries the mode may see, after filtering.

### API
| Method | Path | Purpose |
|:---|:---|:---|
| POST | `/api/search` | Global. Body `{text, tags?}` → `{groups: [{module, label, count, items}], more}` |
| POST | `/api/search/module` | Body `{text, module, tags?, limit?, offset?}` → `{items, count, more}` |

`module` is a module's app label (`fiction`); a module's kinds are the kinds whose
`<app_label>` is that label. Labels are code names, not owner data, so an unknown label
simply finds nothing. `label` is the module's display name. `count` in a group is the
number of results shown in it.

POST, so the words never reach a URL, history or server log (privacy.md). An empty or
punctuation-only query returns no results. `tags` are ids, at most 20, AND, with the
same rule as the entry list (a hidden tag answers like an unknown one).

### Privacy
- PUBLIC mode finds only live entries that are not NSFW; there is no "found in an NSFW entry"
  flag (dedup is the only place with one, by design).
- An NSFW entry's words never change a PUBLIC answer: not its results, its count, its
  pages or its order (differential canary check).
- Logs never carry the query text.

### Canary
Search probes (global and module) send every NSFW name and the NSFW-only tag's
name as the query, with and without the tag filter; the differential check covers
groups, counts, `more` and order.
The positive control finds the NSFW entries in PRIVATE mode.

### Tests (written first)
Index follows every entry write, tag rename and purge; trashed entries are not found;
AND and prefix matching, CJK substring; ranking tiers; module and tag filters; global
grouping and the 50 cap; module paging and the 100 cap; `more`; empty query; rebuild
command equals incremental indexing; import-linter allow-list for `vault.internal`;
hypothesis property: PUBLIC results for any query equal the results after deleting
every hidden entry.

### Deferred
- Snippets with the matched words highlighted (with the UI, Phase 9).
- Text from module fields (each module's phase); Ideaverse notes are searched by the
  Reader and RAG (Phase 8), not by this index.

Decisions (owner, 2026-11-25): global search (header) and module search (per module);
global results grouped by module, 50 in all; module search at most 100, 20 per page by
default (final page size with the UI); `more` flag at the cap; header suggestions as you
type (5 results and "Xem tất cả") with the UI in Phase 9; all words must match, last word
may be unfinished; ranking as above; trash not searched; tag names searched.
Owner OK (2026-11-25): an import-linter allow-list guards `vault.internal`.

---

## Slice 8 — Reference data

### What the owner gets
- Three shared lists every module picks from instead of typing free text: **countries**
  (a story's or film's country, a location's country), **languages** (a work's original
  language) and **currencies** (finance, Phase 6).
- Names in Vietnamese and English; a currency also has its symbol and how many decimal
  places it uses (VND 0, USD 2), which finance needs to store amounts exactly.
- A few rows marked **thường dùng** come first in pickers (Việt Nam, Trung Quốc, Hàn
  Quốc, Nhật Bản…; tiếng Việt, tiếng Trung…; VND, USD, CNY…). The owner changes which in
  admin.
- Read-only lists in the API; editing names and the "thường dùng" mark in admin
  (PRIVATE mode, through services).

### Data
| Model | Fields | Notes |
|:---|:---|:---|
| `Country` | `id` UUIDv7, `code` (ISO 3166-1 alpha-2, unique), `alpha3`, `name_vi`, `name_en`, `common` | 249 rows |
| `Language` | `id`, `code` (ISO 639-1, unique), `name_vi`, `name_en`, `common` | 183 rows |
| `Currency` | `id`, `code` (ISO 4217, unique), `name_vi`, `name_en`, `symbol`, `minor_units`, `common` | ISO 4217 money codes (no fund codes), 155 rows |

Plain models, not entries: they are public standards, not owner records, so every
mode sees them all. Codes are stored upper case for countries and
currencies, lower case for languages, as the standards write them. Modules point at a
row with a foreign key (`PROTECT`, so a used row cannot be deleted).

`EntryName.language` (slice 4) stays its own short list (vi, zh, en, ja, ko, other): it
picks how a name is matched, not which language a work is in.

### Where the data comes from
A generator script (`scripts/gen_reference_data.py`, run by hand, not by the app) builds
`backend/apps/vault/reference_data.json` from two sources:
- the official ISO 4217 list (published by SIX for ISO): which currencies exist and
  their minor units. CLDR's own digits are display digits and differ for 13
  currencies (IQD 3, RSD 2…), so finance takes the ISO value;
- the Unicode CLDR data that the Babel library ships: the country and language code
  lists, alpha-3 codes, Vietnamese and English names, and currency symbols.

The JSON is committed with **fixed UUIDv7 ids**, so both machines create the same rows
(as for the seeded tags), and it only grows: a re-run keeps every id and every row, even
one whose code has since been withdrawn. Babel runs only inside that script through
`uv run --with babel==2.18.0`; it is not a dependency of the app.

### Loading (one place)
`services.load_reference_data()` reads the JSON and inserts every row that is missing,
matched by code. It never changes or deletes an existing row, so the owner's edits stay.
A data migration calls it once (with `apps.get_model`, insert-only, like the tag seed;
the loader uses only the fields the model has at that migration, so later fields in the
file never break it), and `manage.py load_reference_data` runs it again after the JSON
grows. The migration has no reverse step: undoing the table migration drops the rows.

### Use cases (services)
`rename_reference(kind, id, *, mode, name_vi, name_en)` and `set_reference_common(kind,
id, *, mode, common)`, where `kind` is countries, languages or currencies (one rule for
the three lists); ids resolve through the mode-aware selector like every service. The
admin saves through them. Codes, symbols and
decimal places are read-only in admin: they come from the standard. No create or delete
in this slice.

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/reference/countries` | Every country: `id`, `code`, `alpha3`, `name_vi`, `name_en`, `common` |
| GET | `/api/reference/languages` | Every language: `id`, `code`, `name_vi`, `name_en`, `common` |
| GET | `/api/reference/currencies` | Every currency: the above plus `symbol`, `minor_units` |

Ordered `common` first, then by `name_vi` in Vietnamese alphabet order (a ă â b c d đ
e ê …; tone marks only break ties: ngang, huyền, hỏi, ngã, sắc, nặng, as in Vietnamese
dictionaries), from a small pure sort key in `shared.text`: plain
code-point order would put "Đức" after "Zimbabwe". No pagination: each list is a few
hundred short rows, and the UI filters it as the owner types.

### Privacy
- The lists are the same in both modes.
- Later, anything derived from them that touches entries (for example "countries with
  N stories") follows the derived-data rule in its own selector, not here.
- The canary scan probes the three endpoints for the canary and NSFW ids in every
  session state, and the differential check confirms NSFW entries change nothing (no
  positive control: no NSFW data by design).

### Tests (written first)
Loader inserts every row once and is idempotent; it keeps an owner's renamed name and
"thường dùng" mark; fixed ids; codes unique and in the standard's case; decimal places
of VND, USD, JPY, KWD (0, 2, 0, 3); `common` first; Vietnamese order ("Đức" between
"Dominica" and "Ecuador", tones after letters); admin saves through
the services and cannot change codes; migrations forward, and backward to zero (the
table migration drops the rows; the data migration's reverse is a no-op).

### Deferred
- Owner-added rows (a historical or fictional country, a crypto currency): with the
  module that needs them (finance, Phase 6), since owner-added rows are owner data. Their `__str__` must then return the id, like entries (the
  admin history stores it); the standard rows show their name.

Decisions (owner, 2026-11-26): data generated once from CLDR with Babel 2.18.0 (not an
app dependency); insert-only data migration plus `load_reference_data`; ISO 3166-1,
639-1 and active 4217; no owner-added rows before Phase 6; "thường dùng" at start:
countries VN, CN, TW, KR, JP, TH, US, GB; languages vi, zh, en, ja, ko, th; currencies
VND, USD, CNY, JPY, KRW, EUR.
Decisions (owner, 2026-11-26, after review): currencies and minor units from the
official ISO 4217 list; owner edits to names and "thường dùng" shown in both modes; tone
order ngang, huyền, hỏi, ngã, sắc, nặng.

---

## Phase 3 — writes on any entry

Every module's records share these endpoints (added with fiction, 2026-11-26). Ids
resolve through the mode-aware selectors in the services, so a hidden, trashed or
missing id answers the same 404.

| Method | Path | Purpose |
|:---|:---|:---|
| POST | `/api/entries/{id}/names` | Add a name (`text`, `language`, `primary`) |
| DELETE | `/api/names/{name_id}` | Remove a name; an entry keeps at least one (400) |
| POST | `/api/names/{name_id}/primary` | Make it the main name |
| PUT, DELETE | `/api/entries/{id}/tags/{tag_id}` | Put a tag on, take it off (204) |
| PUT | `/api/entries/{id}/rating` | `rating` 1–10 or null |
| PUT | `/api/entries/{id}/favorite` | `favorite` |
| PUT | `/api/entries/{id}/nsfw` | `nsfw`; answers a bare 204; works only under `/api/nsfw/` |

The path says the mark of a new entry (2026-12-23): a story, film, person, account or collection created under `/api/nsfw/` is NSFW from its first
write, elsewhere normal; another kind is refused there. Every create call refuses an unknown key (422), `nsfw` included.

`nsfw` is set, cleared or given at creation only with the PIN (owner, 2026-12-22): "Nhập PIN để thêm, đánh dấu hoặc
bỏ dấu NSFW." No other write changes whether an entry is hidden. Marking another kind: "Chỉ truyện, phim, người và tài khoản
đánh dấu NSFW được."; clearing works for any kind.

---

## Phase 3 — `Work`, the base of fiction and film

### What it is
`vault.models.Work`: an **abstract** model (no table of its own) with the fields and rules
that a story and a film share. `fiction.Fiction(Entry, Work)` and `film.Film(Entry, Work)`
inherit it next to `Entry`, so each work is one entry with its own child table
(ADR-0004). It lives in `vault` because it has no table and no app label of its own;
other apps may import exactly `apps.vault.models.Work` (and its enums), as they import
`Entry` (architecture test, ADR-0005).

### Shared fields
| Field | Type | Notes |
|:---|:---|:---|
| `country` | FK `Country`, null, PROTECT | Where it comes from (reference data) |
| `original_language` | FK `Language`, null, PROTECT | The language it was first written or made in |
| `year` | small int, null, 1000–2100 | First release |
| `release_status` | `ReleaseStatus`, "" = not set | Sắp ra, Đang ra, Hoàn thành, Tạm ngưng, Ngừng hẳn |
| `status` | `ProgressStatus`, "" = not set | The owner's own: Muốn đọc/xem, Đang đọc/xem, Đã đọc/xem, Tạm dừng, Bỏ dở |
| `progress` | text ≤ 50 | Free text where the owner is: "15.5", "Extra 2", "S2E4" |
| `review` | text | The owner's review (plain text; markdown rendering with the UI) |

Names, tags, rating, favourite, NSFW and the trash come from `Entry` and
the vault services, unchanged. `ProgressStatus` labels read "đọc" for a story and "xem"
for a film; the stored values are the same, so lists and reports treat both alike.

### Shared rules (Template Method)
`vault.services.create_work(model, *, mode, now, names, work, nsfw, **own)` and `update_work(model, entry_id, *, mode, now, changes, own_fields)` hold the
rules every work keeps:
- at least one name, the first is primary (vault names, slice 4);
- `country` and `original_language` resolve through `selectors.get_reference(mode=…)`
  (an unknown id is "not found");
- `year` in range; `progress` and `review` trimmed, NFC;
- every write through `create_entry` / `save_with_stamp` (sync, search index);
- `nsfw=True` needs the PIN (`NsfwNeedsPin`);
- an update takes only the work's and the module's own fields; the mark has its own service (`set_nsfw`).

A module's own service first checks its own fields, then calls these with them,
so `Fiction` and `Film` can add rules but never drop one (Liskov, coding-principles).
Its selectors use `selectors.entry_rows`; its search source adds `review` to the
search document. Authors, directors and cast are credits ([people.md](people.md) → Slice 5).

## Reading and watching runs

### What it is
Each time the owner reads a story or watches a film is one **run** ("lần đọc", "lần xem") with its own
dates, result and note, so a reread never overwrites the first time. A film without episodes has no
other place for its watch date: the run is it, and its end alone is enough.

### How the owner uses it
1. *Read long ago.* Opens the story "Truyện A", box "Thêm một lần đọc": Kết quả "Đã đọc", Bắt đầu `2019`,
   Kết thúc `05/2020`, Ghi chú "Đọc bản dịch cũ". Lưu → the page says
   "Lần 1: 2019 → 05/2020 · Đã đọc · Đọc bản dịch cũ".
2. *Reading it again.* The same box on 12/12/2026: Kết quả "Đang đọc", Bắt đầu `12/12/2026`. The page adds
   "Lần 2: từ 12/12/2026 · Đang đọc". Done in January: clicks "Lần 2", Kết quả "Đã đọc", Kết thúc
   `03/01/2027`, Lưu → back on the story: "Lần 2: 12/12/2026 → 03/01/2027 · Đã đọc".
3. *A film seen in one evening.* Adds the film "Phim B" and in the same form Kết quả "Đã xem", Kết thúc
   `20/12/2026`: one Lưu makes both; the page says "Lần 1: 20/12/2026 · Đã xem".
4. *No idea when.* Kết quả "Đã đọc", both dates empty: "Lần 1: không rõ ngày · Đã đọc".
5. *A slip.* Bắt đầu `2021`, Kết thúc `2020`: "Ngày bắt đầu không được sau ngày kết thúc.", what was typed stays.

### Data — `WorkRun` (child record of `Entry`, in `vault`)
| Field | Type | Notes |
|:---|:---|:---|
| `entry` | FK `Entry`, CASCADE | A story or a film (its model is a `Work`) |
| `status` | `RunStatus`: `in_progress`, `done`, `dropped` | The values and labels of `ProgressStatus`: Đang đọc / Đã đọc / Bỏ dở, "xem" for a film. Label "kết quả" |
| `started_on`, `ended_on` | partial date, "" = not known | Labels "bắt đầu", "kết thúc" |
| `note` | text, "" | Label "ghi chú"; plain text, no limit, like the review |

One table in `vault`, not one per module: the rules are the same for both, as names and tags are.
At most one run of an entry is `in_progress` (database constraint), and such a run has no end (check constraint).

**A partial date** is as exact as the owner remembers: a day, a month or a year; an episode keeps a full date or none.
Stored as ISO text cut short (`2019`, `2019-05`, `2019-05-12`), one column: a full date with an
"only the year is right" flag beside it would hold a made-up day. The owner types `12/05/2019`, `05/2019`
or `2019` (day first; ISO is accepted too) and always reads it back in that form.
AniList's dates may miss their month or day too, and Goodreads asks only for the finish year (2026-12-25); one row
per repeat is how Yamtrack does it (assumption, not checked in its code).

### Rules
- The app never makes a date up, as for episodes ([film.md](film.md) → Unknown watch date): an empty date
  is "not known", never today.
- A date is a real one from 1900 to today (Vietnam time); a year or month counts when it has begun, so `2026` is fine in 2026.
- The start may not be after the end where that is certain: `05/2019` → `2019` is fine, `2021` → `2020` is not.
- `in_progress` has no end: a change to it without an `ended_on` key empties the end; one with an end is refused.
- A second run `in_progress` on the same entry is refused.
- A run never changes the work's own `status`, `progress`, rating or episode marks, nor they a run (adding an old run while rereading would change the status wrongly).
- No rating per run; the note can say it.
- **Order**: the run in progress last, the others by start (by end when there is no start), then by end, those without
  any date first (an unknown date is usually an old one), then in the order they were added. "Lần 1, 2…" is the place in this order, never stored.
- Every write stamps the entry; a change that changes nothing writes nothing.

### Use cases, reads, API
- Services: `add_run(entry_id, *, mode, now, run)`, `update_run(run_id, *, mode, now, changes)`,
  `remove_run(run_id, *, mode, now)`. Selectors: `list_runs(entry_id, *, mode)`, `get_run(run_id, *, mode)`.
- Hidden, trashed and missing look alike (404).

| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/entries/{id}/runs` | The runs in order |
| POST | `/api/entries/{id}/runs` | Add `{status, started_on, ended_on, note}`; only `status` is required |
| PATCH | `/api/runs/{run_id}` | Change one |
| DELETE | `/api/runs/{run_id}` | Remove one |

The dates come out as stored (`2019-05`).

### Admin
- The story and film pages: "Các lần đọc" / "Các lần xem", one line per run linking to its page, "—" when none; and the box
  "Thêm một lần đọc" / "Thêm một lần xem" (Kết quả, Bắt đầu, Kết thúc, Ghi chú), on the add page too. Nothing filled = no run.
  "Lưu" with a new run stays on the page, which shows its line.
- A run's own page names its story or film, fixes or deletes the run, then goes back there. New ones are added only on the work's page.
- A line reads "Lần {n}: {dates} · {result} · {note}". Dates: both "2019 → 05/2020"; the same twice "2019"; only the end "05/2020";
  only the start "2019 → không rõ", in progress "từ 2019"; none "không rõ ngày". The note is cut at 100 characters here only.
- Help under both dates: "Ví dụ: 12/05/2019, 05/2019 hoặc 2019. Để trống nếu không nhớ."

| When | Message |
|:---|:---|
| A date it cannot read, before 1900 or after today | Ngày ghi như 12/05/2019, 05/2019 hoặc 2019, từ năm 1900 đến hôm nay; để trống nếu không nhớ. |
| Start after end | Ngày bắt đầu không được sau ngày kết thúc. |
| In progress with an end | Lần đang đọc/xem thì chưa có ngày kết thúc. Xóa ngày kết thúc, hoặc đổi kết quả thành đã xong hay bỏ dở. |
| A second one in progress | Mục này đang có một lần đọc/xem chưa xong. Ghi kết quả cho lần đó trước rồi thêm lần mới. |
| Something typed, no result chosen | Chọn kết quả cho lần đọc/xem này. |
| Not a story or film | Chỉ truyện và phim ghi được lần đọc, lần xem. |

### Where runs go
- **Search**: the notes join the entry's search document. **Assistant**: the runs join the entry's text ("Lần đọc/xem 1: …", whole note).
- **Export**: a column "Các lần đọc" / "Các lần xem" after "Tiến độ": every run as its line on the page, whole notes, separated by "; "; empty when none.
- **Import**: a column "Lần đọc" / "Lần xem" for finished runs, without notes, separated by `;`: each its end, or "bắt đầu → kết thúc"
  (`->` too) with one side empty when not known: `2019; 03/2024 → 05/2024`. Texts: [portability.md](portability.md) → Columns.
- **Sync**: rows of the entry's record, like episodes: one list, one choice in a conflict; "Bản cũ" shows and takes them back with no code of their own. The format version stays; the other machine updates the app first (the existing check and message).
  Dates read there as on the page (`05/2019`).

### Privacy
A run is hidden with its entry (`visible_children`), in every read and write, the search, the export and the assistant's index. No new rule.

### Not included
A rewatch that ticks the episodes again; buttons such as "Đọc lại" that fill today's date and the status in one press (with the UI, Phase 9); filters and statistics by year.

Decisions (owner, 2026-12-25): a date may be only a month or a year, for runs, not for episodes; a run is the watch date of a film without
episodes; a run changes nothing else of the work, and one button for both waits for the UI; one rating per work, none per run; old dates
come in through the import; a new table and its rows in the sync bundles.

## Phase 7 — renaming and tagging an entry from admin

Added with notes ([knowledge.md](knowledge.md), Phase 7 slice 1, 2026-12-13) so an
entry admin can edit the title and tags in one form. Neither has an API endpoint; the
per-name and per-tag endpoints above stay.
- `rename_entry(entry_id, *, mode, now, text)`: the entry's primary name becomes
  `text` (the name rules of `add_name`). Same normalised form as the current primary →
  only its text changes (`cà phê` → `Cà phê`). Same as another name of the entry → that
  name becomes primary with this text, and the old primary is removed. Otherwise a new
  primary name (the old primary's language) replaces the old one. One stamp; the same
  mode rules as `add_name`; nothing written when the text is unchanged.
- `set_entry_tags(entry_id, tag_ids, *, mode, now)`: the entry ends with exactly these
  of the tags this mode sees; tags it cannot see stay as they are. Every id through
  `get_tag` (hidden or unknown → not found); two tags of one single-choice group →
  `OneTagPerGroup` ("Nhóm tag chỉ chọn một (như Kết thúc) chỉ nhận một tag cho mỗi
  mục."), checked before any write by `check_tag_choice(tag_ids, *, mode)`, which the
  admin form also calls. One stamp when
  something changed, none otherwise; the same mode rules as `tag_entry` / `untag_entry`.

Shared admin kit (`admin_kit.py`): `TitledEntryForm` (the title on add and edit, the
name rule on both), `TaggedEntryForm` (check boxes grouped by tag group for the
request's mode, set on the form instance, never on the shared field; `clean_tags`
calls `check_tag_choice`), `TagFilter` (one visible tag, through `entry_rows`), and
`EntryAdminMixin.save_entry_extras` (title → `rename_entry`, tags → `set_entry_tags`,
Yêu thích → `set_favorite`, the rating). The note, collection, feed and place admins
use them. From the Phase 8 review the mixin also owns `save_model` (Template Method:
the module admin gives only `update_from_form` and `create_from_form`), `get_form`
(sets `form.mode`), the tag column and the ★ column.

### A form opened before a change
An admin change form carries a hidden token of what it showed: the revision of the record
(of a collection's items too), hashed (2026-12-21). Saving compares
it with the record as it is now, inside the save's transaction. Different, missing or
malformed: nothing is saved, the page comes back with what was typed, and says "Mục này đã
thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, nên chưa lưu gì. Mở
lại mục này ở tab mới để xem bản mới nhất, chép phần vừa sửa sang đó rồi lưu." It covers
every admin form that changes a synced record. Known limit: when the record itself was
deleted meanwhile, Django's "no longer there" page comes instead and the typed text is lost.
The API gets the same rule with its first real client (Phase 9): an edit
sends the `rev` it saw.

**Deleting a record that has no trash** works the same way (owner, 2026-12-25): runs, follow decisions,
ledger entries, categories, credits, relationships, tags and tag groups. The confirmation page says "Xóa hẳn
<loại> này? Mục này không vào Thùng rác.", shows what would go, and carries the token of that record. When
the record changed after that page was made, or the token is missing, nothing is deleted; the record's own page
opens with the newest version and says "Mục này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi
trang xóa mở ra, nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi bấm Xóa lần nữa nếu vẫn muốn xóa."

What would go is one line, its empty parts left out:

| Record | Line |
|:-|:-|
| run | the run's line with the whole note |
| follow decision | account · decision · date · reason · place |
| ledger entry | "25/12/2026 · Chi · Tiền mặt · Ăn uống › Cà phê · 45 000 VND · cà phê sáng" |
| category | "Chi · Ăn uống › Cà phê" |
| credit | "Phim A · Nguyễn Văn A · Diễn viên · Nhân vật chính · thứ tự 1" |
| relationship | "Nguyễn Văn A — Trần Thị B · <kiểu> · không còn liên lạc · bạn đại học" (contact only when it ended) |
| tag, tag group | "Kết thúc: HE", "Kết thúc" |

**Several at once** ("Xóa các … đã chọn", every kind above but runs and categories, which are deleted one at a
time): the page asks "Xóa hẳn các mục này? Chúng không vào Thùng rác.", lists each line and carries one token over all of them. When any of them changed or is gone,
none is deleted; the same page comes back with the newest version of those still there and a new token, and says
"Có mục đã chọn đã thay đổi hoặc không còn (đồng bộ hoặc tab khác) sau khi trang xóa mở ra, nên chưa xóa gì. Đây
là bản mới nhất: xem lại, rồi xác nhận lần nữa nếu vẫn muốn xóa." When none is left, the list opens and says
"Các mục đã chọn không còn nữa, nên không có gì để xóa." More than 1,000 at once: "Mỗi lần xóa được tối đa 1.000
mục, nên chưa xóa gì. Chọn ít hơn rồi làm lại." (the form would pass the limit of fields in one request). One token, all or nothing, was chosen over a token per
row (which would delete some and leave the owner to find out which) and over deleting one at a time (tedious for
wrong ledger entries).

- What cannot be deleted (a tag group with tags, a category in use, an entry of a closed wallet) is refused with
  its own reason, as before. An entry that was also changed meanwhile, deleted alone, opens first; pressing Xóa again gives the reason.
- PUBLIC mode: a hidden record answers like a missing one, alone and among several; the texts are fixed, with no
  name and no count of what is not shown.
- Pictures have no such check: a picture never changes once added, so the one the owner saw is the one deleted;
  only the "Ảnh chính" tick can change. Entries go to the trash, so they need none either.
- Known limit: putting a tag on more entries does not change the tag, so deleting it is not refused for that.

Creating a named entry (Phase 8 review): `create_named_entry(model, *, mode, now,
names, nsfw, **fields)` refuses an empty name list and an NSFW mark without the PIN or on
a kind that cannot have it, creates the entry and adds the names, the first primary. Every module's create
service calls it; `create_entry` is called only inside `vault` (architecture test).
