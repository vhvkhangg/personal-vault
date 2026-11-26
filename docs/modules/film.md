# Film (`film`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Built on the `Work` base
([vault.md](vault.md) → Phase 3 — `Work`) and the vault core, like
[fiction.md](fiction.md); this spec lists only what differs.

## Purpose
The owner's list of films and series (movies, TV series, anime, documentaries): what each
one is, how far the owner has watched, and what the owner thinks of it.

## Default sensitivity
PUBLIC (brief §6.1). NSFW → PRIVATE; a per-record override as for every entry.

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Film` | `Entry`, `Work` | `format` (`FilmFormat`), `animated` (bool), `season_count` (int ≥ 0, null), `episode_count` (int ≥ 0, null), `cast_text` (text ≤ 500) | One row per film or series |

- `FilmFormat`: Phim lẻ, Phim bộ, Khác. As for stories, where a film comes from is its
  `country` and `original_language`, not its format: an anime is an animated series
  from Japan, a C-drama a series from China.
- `animated` (Hoạt hình): a film or a series can be animated; filterable.
- `creators_text` (from `Work`) holds the director(s); `cast_text` the main cast as
  typed. Both become links to Persons in Phase 4.
- `progress` (from `Work`) is free text: "S2E4", "Tập 12", "45:10".
- Status labels read "xem": Muốn xem, Đang xem, Đã xem, Tạm dừng, Bỏ dở.

## Use cases (services)
- `create_film(*, mode, now, names, format, animated, season_count, episode_count,
  cast_text, work, nsfw, sensitivity_override)`: checks its own fields (format in the
  list, counts ≥ 0, cast ≤ 500 characters, NFC) then `vault.create_work`. The PUBLIC-mode
  rules of `create_work` apply unchanged.
- `update_film(entry_id, *, mode, now, changes)`: the same through `vault.update_work`.
- Names, tags, rating, favourite, sensitivity and the trash: the vault endpoints
  ([vault.md](vault.md) → Phase 3 — writes on any entry).

## Reads, API, admin
As fiction, under `/api/film` (list with filters `status`, `format`, `animated`,
`country`, `tags`; create; detail; patch), module search with `module="film"` (its
search source adds directors, cast and the review), and an admin that writes through the
services, moves to the trash on delete and lists live films only.

## Privacy notes
The same as fiction: every read through `entry_rows` / `get_entry`; the canary factory
gains a PUBLIC film and PRIVATE ones (NSFW, override, an animated series from Japan in
progress, a trashed one) with the canary in names, directors, cast and review; probes for
every endpoint and filter, writes included.

## Tests (written first)
Create and update (formats, counts, cast, animated); the shared Work rules still hold
for films (a film cannot drop one); filters and tags; hidden and trashed → 404 on every
endpoint; search by director, cast and review; admin through services and trash on
delete; canary over every endpoint; hypothesis property for the list filters.

## Deferred
- Per-episode records (which episodes were watched): not until needed; `progress` and
  the counts cover "where am I".
- Director and cast as Person links (Phase 4); poster (media, Phase 7); export
  (`portability`, Phase 3 slice 4).
