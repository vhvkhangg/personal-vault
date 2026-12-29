# Fiction (`fiction`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Built on the `Work` base
([vault.md](vault.md) → Phase 3 — `Work`) and the vault core. **Only the latest reading is kept**: "Tiến độ" says
the chapter the owner is at, and the next change overwrites it. No list of readings, no dates (owner, 2026-12-29).

## Purpose
The owner's list of stories (novels, web novels, light novels, comics, manhua, manhwa,
webtoon): what each one is, where the owner is in it, and what the owner thinks of it.
Answers like "truyện HE, 1v1, cổ trang mà mình đang đọc" come from tags and filters.

## NSFW
A story can be marked NSFW. Rules: [privacy.md](../privacy.md).

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Fiction` | `Entry`, `Work` | `format` (`FictionFormat`), `chapter_count` (0–20 000, null), `volume_chapters`, the progress | One row per story |
| `Chapter` | `WorkPart` | see [work-parts.md](work-parts.md) | What the owner keeps about one chapter |

`FictionFormat`: Truyện chữ, Truyện tranh, Khác (owner, 2026-11-26). Where a comic or a
novel comes from (manga, manhua, manhwa; light novel, web novel) is told by `country` and
`original_language`, not by the format.

Chapters, volumes and the progress ("Tiến độ", chosen from the chapters): [work-parts.md](work-parts.md). Only a story has a progress (owner, 2026-12-27);
on the page it stays right after "Trạng thái".

## Use cases (services)
- `create_fiction(*, mode, now, names, format, chapter_count, volume_chapters, progress, work, nsfw)`:
  `vault.create_work` plus its own fields: a format outside the list answers "Định dạng truyện không có trong danh sách.", the others as in [work-parts.md](work-parts.md). An NSFW story needs the PIN. Dedup is a warning the UI shows first
  (`POST /api/dedup` with kind `fiction.fiction`); create never refuses a similar name.
- `update_fiction(entry_id, *, mode, now, changes)`: only the keys given; the same
  rules; a hidden or trashed id is "not found"; an empty change writes nothing.
- Names, tags, rating, favourite, the NSFW mark and the trash: the vault endpoints and
  their rules ([vault.md](vault.md) → Phase 3 — writes on any entry).
- Admin: add (with the primary name, Vietnamese; NSFW with the PIN), edit, and delete
  — which moves the story to the trash; it lists live stories only.

## Reads (selectors)
- `list_fiction(*, mode, status, format, country_id, person_id, tag_ids)`: newest
  first, through
  `selectors.entry_rows` (tag filter with the vault rule); the API pages it.
- `get_fiction(entry_id, *, mode)`: hidden, trashed and missing look alike (404).
- Search: module search with `module="fiction"`; the search source adds the
  `review`. Authors and artists are credits ([people.md](people.md) → Slice 5); `person_id` filters by them.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/fiction` | List with filters (query: `status`, `format`, `country`, `person`, `tags`) |
| POST | `/api/fiction` | Create (body: names, format, work fields) |
| GET | `/api/fiction/{id}` | Detail: the work and story fields (names and tags: `/api/entries/{id}/names`, `/tags`) |
| PATCH | `/api/fiction/{id}` | Change work or fiction fields |

Admin lists, creates and edits through the same services.

## Privacy notes
- Every read through `selectors.entry_rows` / `get_entry`; the canary factory gains
  NSFW stories with the canary in their names and `review`, and probes for every endpoint above, writes included.
- `country` and `original_language` are public reference rows; they reveal nothing.
- `review` is the story's own text: it is hidden with it (search document,
  canary), never another entry's; a credited person's name is never in it.

## Tests (written first)
Work rules (names, year, references by mode); create/update; formats; filters and tags;
hidden/trashed → 404 on every endpoint; search finds a story by its review;
admin goes through services; canary over every endpoint; hypothesis property for the
list filters (PUBLIC equals "without hidden entries").

## Deferred
- Authors as links to people: done in Phase 4 slice 5 ([people.md](people.md) → Slice 5); the typed
  `creators_text` was converted by a data migration and dropped.
- Poster image (media, Phase 7). Export (`portability`, Phase 3 slice 3).

Decisions (owner, 2026-11-26): roadmap slices 1 and 2 merged (Work + fiction), so the
slice ends usable; `Work` is an abstract model in `vault` (no new app label); statuses
and release statuses as in vault.md → Phase 3; formats Truyện chữ, Truyện tranh, Khác;
authors as free text until Phase 4; poster with media (Phase 7); dedup warns, never
blocks; search covers authors and the review.
After review (owner, 2026-11-26): modules may reuse `vault.schemas` `EntryOut`, `ErrorOut`,
`NameIn` (ADR-0005).
