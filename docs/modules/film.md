# Film (`film`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Built on the `Work` base
([vault.md](vault.md) → Phase 3 — `Work`) and the vault core, like
[fiction.md](fiction.md); this spec lists only what differs.

## Purpose
The owner's list of films and series (movies, TV series, anime, documentaries): what each
one is, whether the owner has watched it, and what the owner thinks of it. When it was watched and how
far the owner is are not kept (owner, 2026-12-27).

## NSFW
A film can be marked NSFW; its episodes go with it. Rules: [privacy.md](../privacy.md).

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Film` | `Entry`, `Work` | `format` (`FilmFormat`), `style` (`FilmStyle`), `adapted_from` (FK `vault.Entry`, a story, SET_NULL) | One row per film or series |
| `Episode` | `WorkPart` ([work-parts.md](work-parts.md)) | `film` FK CASCADE, `season` (small int ≥ 1, default 1), `number` (small int ≥ 1) | Unique (film, season, number); ordered by season, number |

- `FilmFormat`: Phim lẻ, Phim bộ, Khác. As for stories, where a film comes from is its
  `country` and `original_language`, not its format: an anime is an animated series
  from Japan, a C-drama a series from China.
- `FilmStyle` (Hình thức): Người đóng (real actors on screen), Hoạt hình, Khác (mixed,
  stop motion…); filterable. A film with actors from Japan is Người đóng + Nhật Bản.
  "Live action" in the owner's sense is a film adapted from a story: that is the
  "Chuyển thể từ" link (`adapted_from`, [people.md](people.md) → Slice 5), not a style.
- Episode and season counts come from the episode list (one fact in one place),
  never typed: the API answers them computed. A movie normally has none; nothing refuses them.
- Directors, screenwriters and cast are credits ([people.md](people.md) → Slice 5).
- Status labels read "xem": Muốn xem, Đang xem, Đã xem, Tạm dừng, Bỏ dở.

## Use cases (services)
- `create_film(*, mode, now, names, format, style, adapted_from, work, nsfw)`:
  checks its own fields (format and style in their lists, the
  source a story this mode sees) then `vault.create_work`, whose rules apply unchanged.
- `update_film(entry_id, *, mode, now, changes)`: the same through `vault.update_work`.
- Episodes ([work-parts.md](work-parts.md): each is a sync record of its own, the film is not stamped; ids by mode):
  - `add_episodes(film_id, *, mode, season, first, last)`: adds the numbers
    `first..last` of that season that are missing (at most 500 at once); a running
    series gets more later.
  - `update_episode(episode_id, *, mode, changes)`, `remove_episode(episode_id, *, mode)`.
- Names, tags, rating, favourite, the NSFW mark and the trash: the vault endpoints
  ([vault.md](vault.md) → Phase 3 — writes on any entry).

## Reads, API, admin
As fiction, under `/api/film` (list with filters `status`, `format`, `style`,
`country`, `person`, `adapted`, `source`, `tags`; create; detail; patch), with `episode_count` and
`season_count` in every film answer; module search with `module="film"` (its search
source adds the review and the texts of its episodes), and an
admin that writes through the services, moves to the trash on delete, lists live films
only and shows one line per season; episodes have pages of their own ([work-parts.md](work-parts.md) → Admin).

| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/film/{id}/episodes` | The film's episodes in order |
| POST | `/api/film/{id}/episodes` | Add episodes `{season, first, last}` |
| PATCH | `/api/episodes/{episode_id}` | `title`, `season`, `number`, `marked`, `note`, `summary` |
| DELETE | `/api/episodes/{episode_id}` | Remove one |

**Export**: the column "Số tập" (the number, empty for none) after "Trạng thái", as a story's "Số chương"; no "Tiến độ", no
"Các lần xem". **Import**: no "Tiến độ", no "Lần xem"; a file that has one is told so like any unknown column
([portability.md](portability.md) → Columns).

## How the owner uses it
1. *A series.* Adds "Phim A", Phim bộ, Trạng thái "Đang xem". When it is finished: Trạng thái "Đã xem", Điểm 9, Nhận xét
   "Kết hơi vội". Nothing to tick per episode.
2. *A film seen in one evening.* Adds "Phim B", Phim lẻ, Trạng thái "Đã xem". Whoever wants to remember the day writes it in Nhận xét.

## Privacy notes
The same as fiction: every read through `entry_rows` / `get_entry`. Episodes are child
records of their film and follow it (`visible_children`): a hidden or trashed film's
episodes answer 404 like missing ones, and its counts never show. The canary factory
gains a normal film and NSFW ones (an animated series from Japan in
progress, a trashed one) with the canary in names, review and every text of an episode; probes for every endpoint and filter, writes included.

## Tests (written first)
Create and update (formats, styles); the shared Work rules still hold for films
(a film cannot drop one); a film has no progress and takes no run ([vault.md](vault.md) → Reading runs);
episodes (add a range, skip existing, the 500 cap, rename, remove, counts); filters and
tags; hidden and trashed → 404 on every
endpoint; search by review; admin through services and trash on
delete; canary over every endpoint; hypothesis property for the list filters.

## Deferred
- "Chuyển thể từ" and directors and cast as people: done in Phase 4 slice 5
  ([people.md](people.md) → Slice 5). Poster (media, Phase 7).

Decisions (owner, 2026-11-26): formats Phim lẻ, Phim bộ, Khác; style (Hình thức)
Người đóng / Hoạt hình / Khác instead of an "animated" box; an episode list in this slice
(counts come from it); cast as free text until
Phase 4; the "adapted from" link with Phase 4.

Decisions (owner, 2026-12-27): watched marks and dates of episodes, a film's progress and "Các lần xem" are
removed; the episode list, status, rating and "Nhận xét" stay. Marks with notes and summaries of episodes, and searching them
(replaces "episode titles not searched" of 2026-11-26): [work-parts.md](work-parts.md).
