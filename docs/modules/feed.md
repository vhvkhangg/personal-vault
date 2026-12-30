# Feed (`feed`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 7 slice 5
([roadmap.md](../roadmap.md) → Phase 7). Built on the vault core (names, tags,
favourite, trash, search, dedup: [vault.md](vault.md)) and the admin kit of notes
([vault.md](vault.md) → Phase 7).

## Purpose
The owner follows a few news sites and blogs through their RSS/Atom feeds (Nguồn tin),
reads the newest articles (Bài mới) in one list, and keeps the ones worth keeping (Bài
đã lưu): saved articles sync to the other machine, have tags and ★, show up in search
and export, and can go into a collection. The app shows titles, short summaries and a
link; the article itself opens on its site in the browser.

## NSFW
Never: sources, new articles and saved articles always show. Rules: [privacy.md](../privacy.md).

## How the owner uses it (admin)
Sites below are examples; tests use made-up feeds served by a fake fetcher.
1. **Thêm nguồn tin.** Nguồn tin → Thêm. Tên `VnExpress – Mới nhất`; Địa chỉ RSS
   `https://vnexpress.net/rss/tin-moi-nhat.rss`; Lưu → the app fetches it at once:
   under Django's saved message, "VnExpress – Mới nhất: 53 bài mới." The list shows Tên,
   Địa chỉ RSS, Lấy lần cuối "15/12/2026 09:30", Kết quả "53 bài mới", Số bài "53 chưa đọc / 53".
2. **Đọc bài mới.** Bài mới → the newest articles of every source on top, only those not read yet (Rules → Read marks): Ảnh, Tiêu đề (a
   link that opens the article on its site in a new tab), Nguồn, Tóm tắt (one line),
   Ngày đăng "15/12/2026 09:12", Đã lưu and Đã đọc (✓ or empty). Filters "đã đọc", "nguồn" and "ngày
   đăng" (Hôm nay / 7 ngày qua / Tháng này); the search box finds words of the title
   or summary.
3. **Lấy bài mới.** Bài mới → the button "Lấy bài mới từ mọi nguồn" (or, on Nguồn tin,
   tick some sources and run the action "Lấy bài mới"). After a few seconds:
   "Đã lấy 8 nguồn: 17 bài mới." An article already in the list is not added twice; a
   site with nothing new adds nothing. A headline the site corrected since, "Bão số 9 đổ bộ
   Huế" → "Bão số 9 đổ bộ Đà Nẵng", now reads as on the site, in the same place of the
   list, and is not counted as new; an article with ✓ keeps the headline it was saved with.
4. **Lưu bài.** On Bài mới, tick two articles and run "Lưu bài" → "Đã lưu 2 bài." They
   get ✓ and appear in Bài đã lưu with Tiêu đề, Trang `vnexpress.net`, Link, Tóm tắt and
   Ngày đăng copied. Saving one of them again → "Chưa lưu bài nào. 1 bài đã lưu từ
   trước, bỏ qua." The owner opens a saved article to add tags, ★ or fix the title.
   Another source brings the same article as `…/bao-so-9.html?utm_source=rss`: it has ✓ too.
5. **Lưu bài từ nơi khác.** Bài đã lưu → Thêm: Tiêu đề `Cách SQLite lưu dữ liệu`, Link
   `https://example.com/sqlite`, Tóm tắt empty; Lưu. A link not starting with http:// or
   https:// → the Link message in Rules; nothing is saved. A link copied from the front page of
   VnExpress, `https://vnexpress.net/bao-so-9-1234567.html#vn_source=Home&vn_medium=Item-1`, is
   saved as `https://vnexpress.net/bao-so-9-1234567.html`, and the same article in Bài mới gets ✓.
6. **Nguồn lỗi.** A site that refuses the app → the result line names it:
   "Đã lấy 8 nguồn: 12 bài mới. 1 nguồn lỗi — Blog X: Trang từ chối cho app đọc RSS
   (lỗi 403). Hãy tìm địa chỉ RSS khác của trang." Kết quả on Nguồn tin shows the same
   message until a later fetch works. The other sources are fetched as usual.
7. **Bỏ nguồn.** Deleting a source moves it to the trash: its new articles leave Bài
   mới and fetching skips it; restoring brings them back. Purging it deletes its new
   articles too. Saved articles stay (they are copies).

### Admin texts and layout
Vietnamese, one message per rule, the same text in the API.
- Section "Nguồn tin" (app); models "nguồn tin", "bài mới", "bài đã lưu" (singular and
  plural alike).
- **Nguồn tin** form, in this order: **Tên** (kit title; help "Ví dụ: VnExpress – Mới
  nhất."), **Địa chỉ RSS** (help "Địa chỉ của RSS/Atom, không phải trang chủ. Ví dụ:
  https://vnexpress.net/rss/tin-moi-nhat.rss. Trên trang web, tìm biểu tượng RSS hoặc
  link có chữ rss, feed, atom."), **Tag**, **Yêu thích** (kit).
  Edit only, read only below them: Lấy lần cuối, Kết quả, Số bài.
  List: Tên · Địa chỉ RSS (first 60 characters, "…" when cut) · Lấy lần cuối
  (dd/mm/yyyy HH:MM, Vietnam time; "Chưa lấy") · Kết quả · Số bài · ★. Filters: tag,
  yêu thích. Action "Lấy bài mới" (selected sources). Order: most recently updated
  first, then newest created (as every entry list).
  Empty: "0 nguồn tin" with Thêm. After saving a new source, or changing its address,
  the app fetches it and adds that source's result line ("{name}: {result}") under
  Django's saved message, as a warning when the fetch failed (the source stays saved).
- **Bài mới** list (read only: no add, edit or delete): Tiêu đề (link, `target="_blank"
  rel="noopener noreferrer"`; no link → plain text) · Nguồn · Tóm tắt (first 120
  characters) · Ngày đăng (dd/mm/yyyy HH:MM; "—") · Đã lưu (✓) · Đã đọc (✓). Filters: đã đọc (Rules → Read marks), nguồn (sources
  this mode sees), ngày đăng (on `sort_at`, so an undated article counts from when the
  app first saw it). Search: words of the title or summary, case and accents as typed
  compared through `normalize_name` ("đà nẵng" finds "Đà Nẵng"); the term goes in a POST
  body, never the URL, and is kept in the server cache (keyed by mode and user, PRIVATE
  only) for 10 minutes or until "Lấy bài mới từ mọi nguồn". Action "Lưu bài". Button above
  the list "Lấy bài mới từ mọi nguồn" (a POST). Order: Ngày đăng, newest first (an
  article without a date counts from when the app first saw it). 100 per page. Empty:
  "0 bài mới. Thêm nguồn tin rồi bấm Lấy bài mới từ mọi nguồn."
- **Bài đã lưu** form: **Tiêu đề** (kit title; help "Ví dụ: Cách SQLite lưu dữ
  liệu."), **Link** (help "Ví dụ: https://example.com/bai-viet. App tự bỏ đuôi theo dõi như
  ?utm_source=…"), **Tóm tắt** (text box,
  5 lines; help "Để trống được."), **Ngày đăng** (optional date and time), **Tag**,
  **Yêu thích**. List: Tiêu đề · Trang · Mở (link "Mở bài",
  new tab) · Ngày đăng · Tag · ★ · Lưu lúc. Filters: tag, yêu thích. Order: newest
  saved first. Deleting moves it to the trash.

## Rules
- **Feed address** (`Source.url`) and **article link** (`Article.url`): trimmed, NFC;
  `http` or `https` with a host; ≤ 2 000 characters. Otherwise → "Địa chỉ phải bắt đầu
  bằng http:// hoặc https://, ví dụ: https://vnexpress.net/rss/tin-moi-nhat.rss." (for a
  source) / "Link phải bắt đầu bằng http:// hoặc https://, ví dụ:
  https://example.com/bai-viet." (for an article). An article link is required.
- **Tracking parts** (`strip_tracking`): a new article's link and a saved article's link (by
  hand, by the API, by "Lưu bài") lose the parts that only tell the site where the reader came from; the
  address of a source stays as typed. Taken out of the query and of the part after `#`, each split on
  `&`, by the name before `=` (percent-decoded, upper and lower case alike): names starting with `utm_`,
  `mtm_`, `itm_`; `vn_source`, `vn_medium`, `vn_campaign`, `vn_campain`, `vn_term`, `vn_thumb`, `vn_aid`
  (VnExpress); `zarsrc`, `gidzl` (Zalo); `fbclid`, `gclid`, `gclsrc`, `dclid`, `gbraid`, `wbraid`, `_gl`,
  `srsltid`, `msclkid`, `twclid`, `yclid`, `ysclid`, `mc_cid`, `mc_eid`, `_hsenc`, `_hsmi`, `mkt_tok`. The rest keeps its
  order and spelling; an emptied query or `#` part goes with its `?` or `#`; a link with none of them does
  not change by a letter (`?id=5`, `#phan-2`, `?ref=home` stay: some sites need them to find the page).
- **One source per address**: a live source with the same address (exact, after
  trimming) → "Đã có nguồn tin với địa chỉ này."; also when a source is taken back from the trash or from a backup ("Bản cũ"). Two machines may still add the
  same address, or save the same article, before syncing; the owner deletes one.
- **A changed address** counts as never fetched ("Lấy lần cuối", "Kết quả", the API) until this machine has fetched it: what is stored belongs to the old one.
- **Fetching** (`adapters.UrlFeedFetcher`, stdlib `urllib`): GET with User-Agent
  `Mozilla/5.0 (compatible; PersonalVault feed reader)`, `If-None-Match` /
  `If-Modified-Since` from the last answer, 20 s timeout, body ≤ 5 MB, urllib's
  redirects (http/https only). Up to 8 sources at once (threads do only the network
  part; parsing and writes run in the request thread, one transaction per source). A
  fetch sends nothing of the owner's but the request itself (owner, ask-first approval).
- **Results** (`FetchOutcome`, kept in `FetchState`, the newest only):
  `new` "N bài mới" (N ≥ 1) · `nothing_new` "Không có bài mới" (304 or nothing new) ·
  `refused` (401, 403, 429) "Trang từ chối cho app đọc RSS (lỗi 403). Hãy tìm địa chỉ
  RSS khác của trang." · `not_found` (404, 410) "Không tìm thấy RSS ở địa chỉ này (lỗi
  404). Hãy kiểm tra lại địa chỉ." · `http_error` (any other status ≥ 400) "Trang báo
  lỗi 500. Hãy thử lại sau." · `network` (timeout, DNS, TLS, connection) "Không kết nối
  được tới trang (mạng lỗi hoặc trang không trả lời sau 20 giây)." · `too_large` "RSS
  lớn quá 5 MB nên app bỏ qua." · `not_a_feed` (feedparser finds no feed version and
  no entries) "Địa chỉ này không phải RSS/Atom. " + the address help above. The status
  code in the text is the real one. A failed fetch keeps the old articles.
- **Summary line** of a run: "Đã lấy {n} nguồn: {k} bài mới." plus, when some failed,
  " {m} nguồn lỗi — {name}: {message}; …". No visible live source → "Chưa có nguồn
  tin nào. Hãy thêm ở Nguồn tin."
- **New articles** (parsing with feedparser; its HTML sanitising stays on): each feed
  entry becomes an `Item` keyed by its id (`entry.id`, else its link without tracking parts, else a SHA-256 of
  title and summary); an existing key follows its source (next rule). Title: tags
  stripped, entities decoded, blank runs collapsed, NFC, ≤ 300 characters ("…" when
  cut); empty → the first 80 characters of the summary, else "(Không có tiêu đề)".
  Summary: `summary`, else the first `content` value, as plain text the same way, ≤ 600
  characters. Link: `entry.link` when it passes the link rule, else empty. Ngày đăng:
  `published_parsed`, else `updated_parsed`, as UTC, else none; `sort_at` = Ngày đăng
  or `first_seen_at`. Plain text means the admin and API never carry the site's HTML.
- **A corrected article**: an existing item in the feed takes the title, summary and link the feed now
  gives (an entry whose title is empty now is titled by its summary, as a new one), and `last_seen_at`. Three things never happen: "(Không có tiêu đề)" or an empty summary or link
  does not replace an old value; Ngày đăng and `sort_at` do not move (a small fix would bring an old article back on
  top); it does not count as new. An item that is **Đã lưu** at that moment keeps all three, so its ✓ stays when the
  site also changes the link; `Article` itself is never written by a fetch. A 304 answer or a failed fetch changes no text.
- **Keeping**: a fetch keeps only the newest 500 entries of the feed (by `sort_at`,
  feed order on ties) before comparing, so a long feed's tail never comes back as new.
  After each fetch of a source, its articles not in its latest feed and not seen for 30
  days are deleted, and beyond its newest 500 (by `sort_at`) too; "N bài mới" counts
  only added articles that survive this. A 304 answer counts as seeing every article of
  the latest feed (`in_latest_feed`). Saved articles are separate entries and never
  deleted by this.
- **A changed address** (owner, 2026-12-21), edited here or received by sync: the unsaved
  articles of the old address belong to another site, so they are hidden at once
  everywhere (lists, counts, search, saving) while `FetchState.fetched_url` differs from
  the source's address, and the next fetch, even a failed one, deletes them. Putting the
  old address back before a fetch shows them again. Saved articles stay.
- **Saving** (`save_items`): copies title (as the primary name, Vietnamese), link,
  summary and Ngày đăng into a new `Article`; `site` = the link's host without `www.`.
  An item without a link is skipped and counted. A live article with
  the same link (exact) → skipped and counted. The message: "Đã lưu {s} bài." (s = 0 → "Chưa lưu
  bài nào."), then " {a} bài đã lưu từ trước, bỏ qua." and " {n} bài không có link nên
  không lưu được." when a or n > 0.
- **Pictures** (owner, 2026-12-29; which one, where from and what is refused: [small-gaps.md](small-gaps.md) → 5. Feeds). `addresses.public_image_url` decides, when a
  feed is read, when the list is drawn and before every request of the app. `save_pictures` runs after `save_items` has committed: 8 at once, 60 s of waiting for the sites, each
  stored as it arrives through `media.add_media`; `adapters.UrlPictureFetcher` looks a name up itself and connects only to a public address it has checked.
- **Read marks** (owner, 2026-12-29; what they do: [small-gaps.md](small-gaps.md) → 5. Feeds). Settled in the build:
  - Without a choice the list shows what is unread, and a search all; a choice made by hand stays in force in a search.
  - A form of the page (actions, "Đánh dấu tất cả đã đọc") acts on the search its page was drawn with; the button also keeps that
    search for the list it comes back to. It leaves out articles fetched after the page was drawn; Django's "select all" does not.
  - An article opened from the page can still be ticked there. A page past the end shows the first one.
  - "Không còn bài nào chưa đọc…" only when nothing else narrows the list. An action that changed nothing: "Không có bài nào cần đánh dấu."
  - Known limit: the button asks for the list again when pressed, so an article marked "chưa đọc" in another tab meanwhile is marked read
    too, and "Hôm nay" pressed after midnight means the new day.
- **Ngày đăng** is within the years 1900 to 2100 ("Ngày đăng phải từ năm 1900 đến năm 2100."); a feed's date outside them counts as none.
- **Đã lưu** on an item: a live article has its link (exact; both were stored without tracking parts).

## Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Source` (nguồn tin) | `Entry` | `url` ("địa chỉ RSS", ≤ 2 000) | Name = primary name; synced; never written by a fetch |
| `FetchState` | — | `source` (one-to-one `Source`, CASCADE, pk), `checked_at`, `outcome` (`FetchOutcome`), `status_code` (null), `new_count`, `fetched_url` (the address the validators belong to), `etag`, `last_modified` (≤ 200 each) | Local to each machine, not synced; a changed address drops the old validators and hides the source's items |
| `Item` (bài mới) | — | `id` (UUIDv7), `source` (FK `Source`, CASCADE), `key` (≤ 1 000), `url`, `title`, `summary`, `image_url` (≤ 2 000, "" = none), `published_at` (null), `first_seen_at`, `last_seen_at`, `in_latest_feed` (in the source's last 200 answer), `sort_at`, `read_at` (null = not read) | Unique (`source`, `key`); index (`sort_at`); local, not synced |
| `Article` (bài đã lưu) | `Entry` | `url` ("link", ≤ 2 000), `site` (≤ 255), `summary` ("tóm tắt", ≤ 600), `published_at` ("ngày đăng", null) | Title = primary name; synced |

- `entry_ptr` with `related_name="+"` on both entries (as `Note`).
- Why items are local (Claude, 2026-12-15): each machine fetches the same sites, so
  syncing items would bring every article twice; fetch results also change on every
  run and would fill the sync bundles. What the owner keeps is the saved article.
- `__str__` of every model returns the id (privacy rules).

## Use cases (services)
- `create_source(*, mode, now, names, url)`,
  `update_source(entry_id, *, mode, now, changes)` (only `url`): the address rules;
  through `vault.create_entry` / `save_with_stamp`, `add_names`,
  as `create_note`; no real change → no write.
- `fetch_sources(source_ids, *, mode, now, fetcher) -> FetchRun`: `source_ids` empty →
  every visible live source; an id the mode cannot see → not found, before any fetch.
  Writes only `FetchState` and `Item` (no outbox row). `FetchRun` holds one
  `SourceResult(source_id, outcome, status_code, new_count)` per source, sorted by
  source name (`shared.text.vietnamese_sort_key`), and `summary_text()`.
- `save_items(item_ids, *, mode, now) -> SaveResult(saved, already_saved, no_link, pictures, no_picture)`
  with `message()`: Rules → Saving; an item the mode cannot see → not found, before any write; one transaction.
- `mark_items(item_ids, *, mode, read, now) -> int` (≤ 1 000; how many changed; an item the mode cannot see → not found, before any write)
  and `mark_all_read(items, *, newest, now) -> int`: no outbox row, the marks stay on this machine.
- `create_article(*, mode, now, names, url, summary, published_at)`,
  `update_article(entry_id, *, mode, now, changes)` (keys `url`,
  `summary`, `published_at`): link rule, summary NFC and trimmed ≤ 600 ("Tóm tắt dài quá
  600 ký tự."), `site` recomputed from the link. A manual article may share a link with
  another (dedup by link is only for `save_items`).

## Reads (selectors)
- `list_sources(*, mode, tag_ids, favorite)`: most recently updated first, then newest
  created; through
  `entry_rows`, with the fetch state and the counts of items and unread items annotated.
- `get_source(entry_id, *, mode)`, `get_article(entry_id, *, mode)`: hidden, trashed
  and missing look alike (404).
- `list_items(*, mode, source_id, since, read)`: `visible_children(owner="source")`,
  `sort_at` newest first, then id; with `saved` annotated (Rules → Đã lưu).
- `list_articles(*, mode, tag_ids, favorite)`: newest saved first.
- Search: module `feed`; sources by name; articles by title, summary and site (search
  source). Dedup kinds `feed.source` and `feed.article` (by name, warns only).

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET / POST | `/api/feed/sources` | List (query `tags`, `favorite`; paged) / create `{names, url}` |
| GET / PATCH | `/api/feed/sources/{id}` | Detail (entry fields, `url`, `checked_at`, `outcome`, `message`, `item_count`) / change `{url}` |
| POST | `/api/feed/fetch` | `{source_ids}` (empty = all) → `{summary, results: [{source_id, outcome, message, new_count}]}` |
| GET | `/api/feed/items` | Paged, query `source`, `since` (date), `read` → `{id, source_id, title, summary, url, image_url, published_at, saved, read}` |
| POST | `/api/feed/items/read` | `{item_ids, read}` → `{changed}` |
| POST | `/api/feed/items/save` | `{item_ids}` → `{saved: [article ids], already_saved, no_link, no_picture, message}` |
| GET / POST | `/api/feed/articles` | List (query `tags`, `favorite`; paged) / create |
| GET / PATCH | `/api/feed/articles/{id}` | Detail / change `{url, summary, published_at}` |

## Export
`feed-sources.md`, "Nguồn tin": Tên · Địa chỉ RSS · Tag · Yêu thích. `articles.md`, "Bài
đã lưu": Tiêu đề · Trang · Link · Ngày đăng (dd/mm/yyyy) · Tag · Yêu thích · Lưu lúc
(dd/mm/yyyy) · Tóm tắt (one line). Sorted by name in Vietnamese order. New articles are
not exported.

## Privacy notes
- Sources and articles through `entry_rows` / `get_entry`; items and fetch states
  through `visible_children(owner="source")`; none of them is ever NSFW.
- Logs carry source and item ids and the outcome code only, never an address, a title
  or a name.
- Admin links to articles use `noreferrer`, so a site never sees the admin address.
- Canary: probes for every endpoint,
  writes included (`fetch` with a fake fetcher), export and module search.

## Deferred
Fetching on a timer or when the app opens, showing the full article
inside the app, OPML import of a source list, favicons (UI,
Phase 9, when the owner asks); articles as a RAG source (Phase 8).

Known limit: two fetches of one source at the same moment; the slower, older answer wins until the next fetch.
Known limits (Claude, 2026-12-26): one article under two real addresses (`http` and `https`, the phone's
page `m.…`) still counts as two; a tracking name not on the list stays in the link. Links stored before 2026-12-26 keep their tail until the article is
saved again: nothing was converted, as there is no real data yet (`PROJECT-BRIEF.md` §11).

Known limits (Claude, 2026-12-15, review nits): an address whose host has Vietnamese
letters (`https://tênmiền.vn/rss`) fails as "Không kết nối được…" (the path and query
are encoded, the host is not converted to punycode); in a feed of more than 500
entries an undated article may come back once as new after 500 newer posts; the
cached Bài mới search survives a lock and unlock within 10 minutes (PRIVATE mode
only). A source on this computer or the local network (`localhost`, `192.168.…`), or a
feed redirecting there, is fetched like any other (Claude, Phase 8 review): the app
only reads the reply, and the owner chooses the sources.

Decisions (owner, 2026-12-15): feedparser as a dependency
([tech-stack.md](../tech-stack.md)) and the app connecting to the sites of the sources
the owner adds; fetching by button only; unsaved articles kept
30 days after they leave the site's feed. Claude (2026-12-15): new articles stay local
to each machine and only saved copies sync; stored as plain text, so no HTML reaches
the admin or the API; fetching with the standard library (no HTTP dependency).
Links and corrected headlines (owner, 2026-12-26: a pasted link is cleaned too; an article with ✓ keeps its
headline in both lists; a corrected one keeps its place and is not new), after Miniflux: it too removes known names from links
and lets an entry follow its feed without moving its date. Different here: names Vietnamese sites use and the part
after `#` (Miniflux reads only the query), a saved article stays as saved, and `ref` stays in the link. Rejected: comparing
clean links but storing the long ones (two forms of one link everywhere), a longer list from ad blockers (names that some sites need).
Settled in the build: `FetchState.fetched_url` and `Item.in_latest_feed` (Models), the
POST search kept in the cache (admin texts), and the address sent through
`iri_to_uri`.
