# Film (`film`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Built on the `Work` base
([vault.md](vault.md) → Phase 3 — `Work`) and the vault core, like
[fiction.md](fiction.md); this spec lists only what differs.

## Purpose
The owner's list of films and series (movies, TV series, anime, documentaries): what each
one is, how far the owner has watched, and what the owner thinks of it.

## NSFW
A film can be marked NSFW; its episodes go with it. Rules: [privacy.md](../privacy.md).

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Film` | `Entry`, `Work` | `format` (`FilmFormat`), `style` (`FilmStyle`), `adapted_from` (FK `vault.Entry`, a story, SET_NULL) | One row per film or series |
| `Episode` | — (child of `Film`) | `film` FK CASCADE, `season` (small int ≥ 1, default 1), `number` (small int ≥ 1), `title` (text ≤ 200), `watched` (bool), `watched_on` (date, null) | Unique (film, season, number); ordered by season, number |

- `FilmFormat`: Phim lẻ, Phim bộ, Khác. As for stories, where a film comes from is its
  `country` and `original_language`, not its format: an anime is an animated series
  from Japan, a C-drama a series from China.
- `FilmStyle` (Hình thức): Người đóng (real actors on screen), Hoạt hình, Khác (mixed,
  stop motion…); filterable. A film with actors from Japan is Người đóng + Nhật Bản.
  "Live action" in the owner's sense is a film adapted from a story: that is the
  "Chuyển thể từ" link (`adapted_from`, [people.md](people.md) → Slice 5), not a style.
- Episode, season and watched counts come from the episode list (one fact in one place),
  never typed: the API answers them computed. A movie has no episodes.
- Directors, screenwriters and cast are credits ([people.md](people.md) → Slice 5).
- `progress` (from `Work`) is free text: "S2E4", "Tập 12", "45:10".
- Status labels read "xem": Muốn xem, Đang xem, Đã xem, Tạm dừng, Bỏ dở.

## Use cases (services)
- `create_film(*, mode, now, names, format, style, adapted_from, work, nsfw)`:
  checks its own fields (format and style in their lists, the
  source a story this mode sees) then `vault.create_work`, whose rules apply unchanged.
- `update_film(entry_id, *, mode, now, changes)`: the same through `vault.update_work`.
- Episodes (each write stamps the film, so sync sees it; ids by mode):
  - `add_episodes(film_id, *, mode, now, season, first, last)`: adds the numbers
    `first..last` of that season that are missing (at most 500 at once); a running
    series gets more later.
  - `update_episode(episode_id, *, mode, now, changes)`: `title`, `watched`,
    `watched_on`. The dates: Unknown watch date, below.
  - `mark_watched_up_to(film_id, *, mode, now, season, number, watched_on=None)`: every
    episode before it (earlier seasons, and this season up to `number`) becomes watched.
  - `remove_episode(episode_id, *, mode, now)`.
- `progress` stays the owner's own text; it is never overwritten from the episodes.
- Names, tags, rating, favourite, the NSFW mark and the trash: the vault endpoints
  ([vault.md](vault.md) → Phase 3 — writes on any entry).

## Reads, API, admin
As fiction, under `/api/film` (list with filters `status`, `format`, `style`,
`country`, `person`, `adapted`, `source`, `tags`; create; detail; patch), with `episode_count`, `season_count` and
`watched_count` in every film answer; module search with `module="film"` (its search
source adds the review; episode titles are not searched), and an
admin that writes through the services, moves to the trash on delete, lists live films
only and shows the episodes read-only (episodes and watched per season).

| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/film/{id}/episodes` | The film's episodes in order |
| POST | `/api/film/{id}/episodes` | Add episodes `{season, first, last}` |
| POST | `/api/film/{id}/episodes/watched-up-to` | `{season, number, watched_on}`; no date = unknown |
| PATCH | `/api/episodes/{episode_id}` | `title`, `watched`, `watched_on` |
| DELETE | `/api/episodes/{episode_id}` | Remove one |

## Unknown watch date
An episode can be watched with no date: `watched` true and `watched_on` empty means the owner
watched it and does not know when. The app never makes a date up.

**How the owner uses it**
1. *Just watched one.* Ticks "Tập 5" on 25/12/2026: the date is 25/12/2026, nothing to type.
2. *Watched it long ago.* Ticks "Tập 5" and chooses "Không rõ ngày": watched, no date.
3. *Catching up.* "Đã xem tới tập 12" of season 2: season 1 and the first 12 episodes become
   watched with no date. Episodes watched before keep what they had, a date or none.
4. *Twelve in one day.* The same with the date 20/12/2026: every episode it newly marks gets it.
5. *A wrong date.* Empties the date of a watched episode: it stays watched, with no date.

**Rules**
- `update_episode`: an episode that goes from unwatched to watched with no `watched_on` key gets
  today (Vietnam time); `watched_on: null` keeps it empty. On an episode already watched,
  `null` empties the date and a missing key leaves it alone: a new title, or `watched: true`
  sent again, never dates it. Unmarking clears the date; a date on an unwatched episode is
  refused as before.
- `mark_watched_up_to`: the newly marked episodes get `watched_on`, empty when it is not given;
  those already watched are not touched, one without a date included.
- One tick means "just now", many at once usually mean "some time before now": hence the two
  defaults.
- The film's admin page says how many have no date: "Mùa 1: 12 tập, đã xem 10 (4 tập không rõ
  ngày)"; without any, as before: "Mùa 1: 12 tập, đã xem 10". Counted by the same selector, so
  a hidden film shows nothing in PUBLIC mode.
- Nothing else reads the date: the export and the counts use the mark only, an import has no
  episodes, the assistant does not read them. The column was empty-able from the start, so
  there is no migration and the sync format stays; the pages that compare versions show an
  empty date as "—".

**Not included**: ticking episodes in the admin (they wait for the UI, as before), a date known
only to the month or year. When a film without episodes was watched is one of its runs ([vault.md](vault.md) → Reading and watching runs).

**Tests**: each rule above, in the service and once through the API; the admin line with and
without unknown dates; an undated watched episode reaches the other machine as it is.

## Privacy notes
The same as fiction: every read through `entry_rows` / `get_entry`. Episodes are child
records of their film and follow it (`visible_children`): a hidden or trashed film's
episodes answer 404 like missing ones, and its counts never show. The canary factory
gains a normal film and NSFW ones (an animated series from Japan in
progress, a trashed one) with the canary in names, review and episode titles; probes for every endpoint and filter, writes included.

## Tests (written first)
Create and update (formats, styles); the shared Work rules still hold for films
(a film cannot drop one); episodes (add a range, skip existing, the 500 cap, mark and
unmark, watched up to across seasons, remove, counts); filters and
tags; hidden and trashed → 404 on every
endpoint; search by review; admin through services and trash on
delete; canary over every endpoint; hypothesis property for the list filters.

## Deferred
- "Chuyển thể từ" and directors and cast as people: done in Phase 4 slice 5
  ([people.md](people.md) → Slice 5). Poster (media, Phase 7).

Decisions (owner, 2026-11-26): formats Phim lẻ, Phim bộ, Khác; style (Hình thức)
Người đóng / Hoạt hình / Khác instead of an "animated" box; an episode list with watched
marks in this slice (counts come from it); `progress` never overwritten; episode titles
not searched; marking one watched sets today's date, editable; cast as free text until
Phase 4; the "adapted from" link with Phase 4.

Decisions (owner, 2026-12-25): "đã xem tới tập N" with no date means no known date; one tick still
means today; ticking episodes in the admin waits for the UI; a date known only to the month or year is
for runs, an episode keeps a full date or none.
