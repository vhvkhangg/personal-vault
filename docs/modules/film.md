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
| `Film` | `Entry`, `Work` | `format` (`FilmFormat`), `style` (`FilmStyle`), `cast_text` (text ≤ 500) | One row per film or series |
| `Episode` | — (child of `Film`) | `film` FK CASCADE, `season` (small int ≥ 1, default 1), `number` (small int ≥ 1), `title` (text ≤ 200), `watched` (bool), `watched_on` (date, null) | Unique (film, season, number); ordered by season, number |

- `FilmFormat`: Phim lẻ, Phim bộ, Khác. As for stories, where a film comes from is its
  `country` and `original_language`, not its format: an anime is an animated series
  from Japan, a C-drama a series from China.
- `FilmStyle` (Hình thức): Người đóng (real actors on screen), Hoạt hình, Khác (mixed,
  stop motion…); filterable. A film with actors from Japan is Người đóng + Nhật Bản.
  "Live action" in the owner's sense is a film adapted from a story: that is the
  "Chuyển thể từ" link (Deferred), not a style.
- Episode, season and watched counts come from the episode list (one fact in one place),
  never typed: the API answers them computed. A movie has no episodes.
- `creators_text` (from `Work`) holds the director(s); `cast_text` the main cast as
  typed. Both become links to Persons in Phase 4.
- `progress` (from `Work`) is free text: "S2E4", "Tập 12", "45:10".
- Status labels read "xem": Muốn xem, Đang xem, Đã xem, Tạm dừng, Bỏ dở.

## Use cases (services)
- `create_film(*, mode, now, names, format, style, cast_text, work, nsfw,
  sensitivity_override)`: checks its own fields (format and style in their lists, cast
  ≤ 500 characters, NFC) then `vault.create_work`. The PUBLIC-mode rules of
  `create_work` apply unchanged.
- `update_film(entry_id, *, mode, now, changes)`: the same through `vault.update_work`.
- Episodes (each write stamps the film, so sync sees it; ids by mode):
  - `add_episodes(film_id, *, mode, now, season, first, last)`: adds the numbers
    `first..last` of that season that are missing (at most 500 at once); a running
    series gets more later.
  - `update_episode(episode_id, *, mode, now, changes)`: `title`, `watched`,
    `watched_on`. Marking watched sets `watched_on` to today (Vietnam time) unless one
    is given; unmarking clears it.
  - `mark_watched_up_to(film_id, *, mode, now, season, number)`: every episode before it
    (earlier seasons, and this season up to `number`) becomes watched, today if unset.
  - `remove_episode(episode_id, *, mode, now)`.
- `progress` stays the owner's own text; it is never overwritten from the episodes.
- Names, tags, rating, favourite, sensitivity and the trash: the vault endpoints
  ([vault.md](vault.md) → Phase 3 — writes on any entry).

## Reads, API, admin
As fiction, under `/api/film` (list with filters `status`, `format`, `style`,
`country`, `tags`; create; detail; patch), with `episode_count`, `season_count` and
`watched_count` in every film answer; module search with `module="film"` (its search
source adds directors, cast and the review; episode titles are not searched), and an
admin that writes through the services, moves to the trash on delete, lists live films
only and shows the episodes read-only (episodes and watched per season).

| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/film/{id}/episodes` | The film's episodes in order |
| POST | `/api/film/{id}/episodes` | Add episodes `{season, first, last}` |
| POST | `/api/film/{id}/episodes/watched-up-to` | `{season, number}` |
| PATCH | `/api/episodes/{episode_id}` | `title`, `watched`, `watched_on` |
| DELETE | `/api/episodes/{episode_id}` | Remove one |

## Privacy notes
The same as fiction: every read through `entry_rows` / `get_entry`. Episodes are child
records of their film and follow it (`visible_children`): a hidden or trashed film's
episodes answer 404 like missing ones, and its counts never show. The canary factory
gains a PUBLIC film and PRIVATE ones (NSFW, override, an animated series from Japan in
progress, a trashed one) with the canary in names, directors, cast, review and episode
titles; probes for every endpoint and filter, writes included.

## Tests (written first)
Create and update (formats, styles, cast); the shared Work rules still hold for films
(a film cannot drop one); episodes (add a range, skip existing, the 500 cap, mark and
unmark with today's date, watched up to across seasons, remove, counts); filters and
tags; hidden and trashed → 404 on every
endpoint; search by director, cast and review; admin through services and trash on
delete; canary over every endpoint; hypothesis property for the list filters.

## Deferred
- "Chuyển thể từ" (adapted from): a link from a film (a live action) to the story
  it adapts, hidden in PUBLIC mode when the source is PRIVATE; with the links between
  entries in Phase 4 (owner, 2026-11-26).
- Director and cast as Person links (Phase 4); poster (media, Phase 7); export
  (`portability`, Phase 3 slice 3).

Decisions (owner, 2026-11-26): formats Phim lẻ, Phim bộ, Khác; style (Hình thức)
Người đóng / Hoạt hình / Khác instead of an "animated" box; an episode list with watched
marks in this slice (counts come from it); `progress` never overwritten; episode titles
not searched; marking watched sets today's date, editable; cast as free text until
Phase 4; the "adapted from" link with Phase 4.
