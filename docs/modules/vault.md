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

## Open questions (slice 3)
Asked in chat, ranked, each with a default; answers are folded in above.
