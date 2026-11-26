# Fiction (`fiction`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Built on the `Work` base
([vault.md](vault.md) → Phase 3 — `Work`) and the vault core.

## Purpose
The owner's list of stories (novels, web novels, light novels, comics, manhua, manhwa,
webtoon): what each one is, where the owner is in it, and what the owner thinks of it.
Answers like "truyện HE, 1v1, cổ trang mà mình đang đọc" come from tags and filters.

## Default sensitivity
PUBLIC (brief §6.1). NSFW → PRIVATE; a per-record override as for every entry.

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Fiction` | `Entry`, `Work` | `format` (`FictionFormat`), `chapter_count` (int ≥ 0, null) | One row per story |

`FictionFormat`: Truyện chữ, Truyện tranh, Khác (owner, 2026-11-26). Where a comic or a
novel comes from (manga, manhua, manhwa; light novel, web novel) is told by `country` and
`original_language`, not by the format.

## Use cases (services)
- `create_fiction(*, mode, now, names, format, chapter_count, work, nsfw,
  sensitivity_override)`: `vault.create_work` plus `format` and `chapter_count ≥ 0`. In
  PUBLIC mode a story that would be PRIVATE (NSFW, an override) is refused with a fixed
  message: PUBLIC mode never handles a PRIVATE record. Dedup is a warning the UI shows first
  (`POST /api/dedup` with kind `fiction.fiction`); create never refuses a similar name.
- `update_fiction(entry_id, *, mode, now, changes)`: only the keys given; the same
  rules; a hidden or trashed id is "not found"; an empty change writes nothing.
- Names, tags, rating, favourite and the trash: the vault endpoints
  (`/api/entries/{id}/names`, `/tags/{tag_id}`, `/rating`, `/favorite`, `/trash`;
  `/api/names/{id}`), and sensitivity (`PUT /api/entries/{id}/sensitivity`, also in
  PUBLIC mode to hide something at once; it answers a bare 204).
- Admin: add (with the primary name, Vietnamese, and NSFW / override), edit, and delete
  — which moves the story to the trash; it lists live stories only.

## Reads (selectors)
- `list_fiction(*, mode, status, format, country_id, tag_ids)`: newest first, through
  `selectors.entry_rows` (tag filter with the vault rule); the API pages it.
- `get_fiction(entry_id, *, mode)`: hidden, trashed and missing look alike (404).
- Search: module search with `module="fiction"`; the search source adds
  `creators_text` and `review`.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/fiction` | List with filters (query: `status`, `format`, `country`, `tags`) |
| POST | `/api/fiction` | Create (body: names, format, work fields) |
| GET | `/api/fiction/{id}` | Detail: the work and story fields (names and tags: `/api/entries/{id}/names`, `/tags`) |
| PATCH | `/api/fiction/{id}` | Change work or fiction fields |

Admin (PRIVATE mode) lists, creates and edits through the same services.

## Privacy notes
- Every read through `selectors.entry_rows` / `get_entry`; the canary factory gains
  PRIVATE stories (NSFW, override) with the canary in their names, `creators_text` and
  `review`, and probes for every endpoint above, writes included.
- `country` and `original_language` are public reference rows; they reveal nothing.
- `creators_text` and `review` are the story's own text: they follow its sensitivity
  (search document, canary), never another entry's.

## Tests (written first)
Work rules (names, year, references by mode); create/update; formats; filters and tags;
hidden/trashed → 404 on every endpoint; search finds a story by author and review;
admin goes through services; canary over every endpoint; hypothesis property for the
list filters (PUBLIC equals "without hidden entries").

## Deferred
- Author as a link to a Person (Phase 4): `creators_text` is converted then, in a data
  migration the owner approves.
- Poster image (media, Phase 7). Export (`portability`, Phase 3 slice 4).

Decisions (owner, 2026-11-26): roadmap slices 1 and 2 merged (Work + fiction), so the
slice ends usable; `Work` is an abstract model in `vault` (no new app label); statuses
and release statuses as in vault.md → Phase 3; formats Truyện chữ, Truyện tranh, Khác;
authors as free text until Phase 4; poster with media (Phase 7); dedup warns, never
blocks; search covers authors and the review.
After review (owner, 2026-11-26): `PUT /api/entries/{id}/sensitivity` works in PUBLIC mode
too and answers a bare 204; modules may reuse `vault.schemas` `EntryOut`, `ErrorOut`,
`NameIn` (ADR-0005).
