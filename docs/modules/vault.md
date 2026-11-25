# Vault (`vault`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). The shared core every module builds
on ([ADR-0004](../adr/0004-entry-base-table.md), [data-model.md](../data-model.md)).
Privacy rules it implements: [privacy.md](../privacy.md).

## Purpose
One `Entry` row behind every main record (story, film, account, wallet…), carrying what
all modules share, plus the one visibility filter that decides what PUBLIC mode may see,
and the canary test that proves no endpoint leaks PRIVATE data.

## Default sensitivity
Not a module of its own: each kind of entry has the default of its module (brief §6.1).

---

## Slice 3 — Entry core and canary harness

### What the owner gets
Nothing new on screen yet: no module stores entries until Phase 3. What this slice
delivers is the guarantee every later module relies on, tested before any real data
exists: PRIVATE entries cannot appear in PUBLIC mode through any endpoint, and every new
endpoint is scanned automatically.

### Data — new fields on `Entry`
| Field | Type | Notes |
|:---|:---|:---|
| `kind` | text, indexed | `"<app_label>.<model>"` of the child, set by the child's create service |
| `sensitivity_override` | `PUBLIC` / `PRIVATE`, null | Set by the owner per record; null = use the module default |
| `nsfw` | bool, default false | Always forces PRIVATE |
| `rating` | small int 1–10, null | Null = not rated. Database check constraint |
| `favorite` | bool, default false | |
| `rev` | UUID | UUIDv7, new on every write (sync revision, ADR-0003) |
| `created_at`, `updated_at` | exist | From now on set by services through the clock adapter |

`Sensitivity` (`PUBLIC`, `PRIVATE`) joins `PrivacyMode` in `shared/privacy.py`.
Trash (`deleted_at`) comes in slice 6.

### Kinds registry (Registry pattern)
`vault.kinds.register(kind, *, public_by_default)` is called by each module in its
`AppConfig.ready()`. `public_by_default` is exactly `True`, `False`, or a database
condition for modules whose default depends on a field (people: social accounts and
creators PUBLIC, acquaintances PRIVATE). Anything else is refused. A condition must
positively select the PUBLIC rows: negation (`~Q`) is refused, because it also matches
NULL and missing child rows. Registering the same rule twice is harmless; a different
rule for the same kind is an error. Subclassing `apps.vault.models.Entry` and importing
`apps.vault.kinds` are the two named exceptions to the cross-app import rule (ADR-0005).

### Effective sensitivity (one place, two forms)
Order: `nsfw` → PRIVATE; kind not registered on this machine → PRIVATE, even with an
override (a newer machine may have rules this one does not know); override → that value;
registered default → that value. Written once, in `vault/sensitivity.py`:
- `effective_sensitivity(entry)` for one record (Python);
- `with_sensitivity(queryset)` annotates each row in the same query, so lists show the
  effective sensitivity without a query per row.
- `vault.selectors.visible(queryset, *, mode)` for queries: PRIVATE mode returns the
  queryset unchanged; PUBLIC mode keeps only rows that resolve to PUBLIC, written as one
  database condition so counts and pagination are filtered too. Works on `Entry` and on
  every child model. `visible_children(queryset, *, mode, owner="entry")` filters child
  records through their owner.
A hypothesis property test checks that both forms always agree.

### Use cases (services)
- `save_with_stamp(entry, *, now, fields)`: saves the changed fields plus `updated_at`
  and a new `rev`; every write service of every module saves through it, so no write can
  skip the sync revision (the outbox hooks in here in Phase 5).
- `set_sensitivity(entry_id, *, mode, override, nsfw, now)`, `set_rating(...)`,
  `set_favorite(...)`: resolve the id through `visible(..., mode=mode)` first, so a
  hidden id raises `EntryNotFound` exactly like a missing one.

### API (read only in this slice)
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/entries` | Paginated list visible in the current mode: `id`, `kind`, `rating`, `favorite`, `sensitivity` (effective) |
| GET | `/api/entries/{id}` | One entry; 404 if missing **or** hidden (one exception handler in `config/api.py` maps `EntryNotFound`) |

Writes through the API come with the first module that needs them (Phase 3).

### Canary harness (`backend/tests/canary/`)
- **Factory**: creates test-app notes (the test app has no services, so the factory
  writes rows directly); every text field of a PRIVATE record and of its child records
  gets `CANARY-PRIVATE`. Covers every resolution path: NSFW (also with override PUBLIC),
  override, PRIVATE module default, condition not met or unknown, unregistered kind
  (also with override PUBLIC), empty kind, child records.
- **Probes**: one file lists, for every (method, path) — API operations from the OpenAPI
  schema, other pages from the URL resolver — how to call it: path with `{id}`, JSON body
  with `{name}` (replaced by each PRIVATE name), and a required `returns_data`. An
  endpoint with no probe and no allow-list reason fails the test, so a new endpoint or a
  new method cannot be forgotten. Admin URLs are allow-listed: they are PRIVATE-only and
  their gate is tested in `users`; the admin gate redirect may carry a UUID.
- **Checks in PUBLIC mode**, under four session states set before every request (none,
  garbage, idle-expired, logged-in PUBLIC): no header, cookie or body contains the canary
  or a PRIVATE UUID; no log line contains the canary (ids are allowed, hard rule 2); a
  PRIVATE detail answers exactly like an unknown id; data endpoints answer identically
  with and without the PRIVATE fixtures (catches counts and totals).
- **Positive control**: in PRIVATE mode the same scan finds the canary on every data
  endpoint, so the test cannot pass by testing nothing.
- **Self-test**: deliberately leaky endpoints, mounted only in test settings, must be
  caught: a detail without the filter (canary and hidden-vs-unknown checks) and a count
  of all rows (differential check).
- **Not covered yet**: relations between entries (links, prefetch, counts over related
  entries) and link rows that need both ends visible; their fixtures and checks come
  with the first module that links entries.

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
follow their entry's sensitivity (they are child records), and a name change is an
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
    PRIVATE names cannot change which visible names are shown or their order.
  - A database trigger removes a name's index rows whenever the name row is deleted,
    including when its entry is deleted.
- **Scope**: by default within the same kind (a story is checked against stories); the
  caller may ask for all kinds.

### Privacy (docs/privacy.md → Dedup)
- Matches are filtered by the entry's visibility in the request's mode.
- In PUBLIC mode, when a match exists only among hidden entries, the answer says only
  `private_exact: true` with the fixed text "Đã có trong mục riêng tư", or
  `private_similar: true` with "Có thể trùng với một mục riêng tư": no id, name, kind or
  count. The flags are computed over every kind, so asking kind by kind cannot reveal
  the hidden entry's kind. This reveals that *some* private entry has that name, which the brief accepts
  (§4.3) so the owner does not add a duplicate.
- The term travels only in a POST body; it is never logged.

### Use cases (services)
`add_name(entry_id, *, mode, text, language, primary, now)`, `remove_name(name_id, *,
mode, now)`, `set_primary_name(name_id, *, mode, now)`. Ids resolve through the mode, so
a hidden entry's names cannot be changed in PUBLIC mode. Write API comes with Phase 3.

### Reads and API
| Method | Path | Purpose |
|:---|:---|:---|
| POST | `/api/dedup` | Body `{text, kind}` or `{text, all_kinds: true}` (exactly one) → `{exact: [...], similar: [...], private_exact, private_similar, message?}`; each match is `{entry_id, kind, name, language}` |
| GET | `/api/entries/{id}/names` | The entry's names (404 if hidden or missing) |
`EntryOut` gains `name` (the primary name, or empty).

### Canary
- PRIVATE fixtures get names that contain the canary; the dedup probe posts every
  PRIVATE name (`{name}` placeholder) and checks no canary or PRIVATE id comes back.
- PRIVATE fixtures have distinct names plus Chinese aliases of 2 and 4 characters; the
  dedup probes post each of them, once with `all_kinds` and once with a `kind`.
- The differential check covers dedup with only the approved flags removed
  (`private_exact`, `private_similar`, `message`); the match lists must be identical
  with and without the PRIVATE fixtures. A hypothesis property test checks the same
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
- Manage groups and tags in Django admin (PRIVATE mode): create, rename, delete.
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
Tags are the owner's own words and can say something private on their own (a trope
used only on PRIVATE stories). So:
- In PUBLIC mode a tag is listed only if at least one visible entry has it, and its
  count counts visible entries only (derived-data rule in docs/privacy.md). A group is
  listed only if it has such a tag, since its name can be private too. A group's name
  still shows when any of its tags is on a visible entry, so the owner keeps PUBLIC
  tags out of groups meant for PRIVATE entries. PRIVATE mode lists every group.
- Filtering by a tag that only hidden entries use returns the same empty page as an
  unknown tag id. Tag ids travel in the query string (UUIDs only, never names).
- An entry's tags are read through its entry (hidden entry → 404).
- Tag ids given to services resolve through the mode: in PUBLIC mode a tag no visible
  entry has answers like an unknown id. Consequence: in PUBLIC mode a record can only be
  tagged with tags that some visible record already has; new or private-only tags are
  used in PRIVATE mode.
- Group and tag management (create, rename, delete, name checks) sees every row, so a
  duplicate error could reveal a private-only tag: those services refuse to run outside
  PRIVATE mode. Admin, the only caller, is PRIVATE-only and shows everything.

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
| GET | `/api/tags` | Groups in order (PUBLIC: only those with a visible tag), each with its visible tags and counts |
| GET | `/api/entries?tags=<id>&tags=<id>` | Entries with **all** the given tags (AND), visible in this mode; ≤ 20 ids, else 422 |
| GET | `/api/entries/{id}/tags` | The entry's tags (404 if hidden or missing) |

### Seed data
A migration adds the starting groups and tags (forward only inserts and skips what
exists; reverse removes only seeded rows no entry uses; owner approved 2026-11-25):
Kết thúc (single choice: HE, BE, OE), Cặp đôi (1v1), Bối cảnh (Cổ Trang, Hiện Đại),
Thể loại (no tags yet), Khác. The seeded rows
have fixed ids, so both machines create the same rows and sync sees one "HE", not two.
`TagGroup` and `Tag` `__str__` return the id (the admin history log stores it); admin
shows names through its own labels.

### Canary
PRIVATE fixtures get a tag used only by PRIVATE entries and named with the canary; the
scan checks `/api/tags` never shows it or counts PRIVATE entries (differential), that
filtering by it answers like an unknown id, and the entry-tags endpoint per id.

### Tests (written first)
Normalised uniqueness; single-choice replacement; delete group refused with tags; delete
tag untags entries; AND filter; PUBLIC listing hides private-only tags and counts only
visible entries; hidden entry's tags 404; admin goes through services; hypothesis
property: the PUBLIC tag counts equal the counts after deleting hidden entries.

Decisions (owner, 2026-11-25): private-only tags hidden in PUBLIC mode; seed data as
above (no "NP"); Kết thúc single choice; AND filter; tags shared by every kind; delete
rules as above; tag names in word capitals; groups with no visible tag hidden in PUBLIC
mode; a tag no visible entry has is usable only in PRIVATE mode.
