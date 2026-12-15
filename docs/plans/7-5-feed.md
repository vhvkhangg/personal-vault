# Plan 7.5 — Feed (`feed`)

Spec: [modules/feed.md](../modules/feed.md). Every rule, label, text and walk-through is
there; copy the texts exactly. Recipe: [adding-a-module.md](../adding-a-module.md);
templates: `apps/knowledge` (entry module with the admin kit, search source, exporter),
`apps/media/adapters.py` (a Protocol adapter with a fake in tests), `apps/sync/admin.py`
`MachineAdmin` (a changelist button posting to an admin URL).

## Goal
The owner adds RSS sources in admin, fetches them by a button or action, reads new
articles in one list, saves the ones worth keeping (tags, ★, search, export, sync) and
adds saved articles by hand; the API does the same; PUBLIC mode never sees a hidden
source, its articles or a hidden saved article.

## Approved ask-first items (owner, 2026-12-15)
- App label `feed` (permanent, ADR-0001; listed in the brief).
- Dependencies `feedparser==6.0.14` (pulls `feedparser-sgmllib==2.1.0`): pin in
  `pyproject.toml`, `uv lock` (rows already in `docs/tech-stack.md`).
- Network: GET requests to the addresses of the sources the owner adds, only when the
  owner fetches. Nothing else is sent.
- Nothing else. If the work seems to need more (another dependency, a sync format
  change, a data migration), stop and report.

## Settled with this plan
- **App** `apps/feed`: `apps.py` (verbose "Nguồn tin"; registers kinds `feed.source`
  and `feed.article` with `public_by_default=True`, the article search source, both
  exporters), `models.py`, `adapters.py`, `parsing.py` (pure: feedparser result → item
  values; sits in the `(adapters)` layer slot or below it), `services.py`,
  `selectors.py`, `schemas.py`, `api.py`, `admin.py`, `search_sources.py`,
  `exports.py`, migration `0001`, `templates/feed/item_change_list.html`, `tests/`.
- **Models** as the spec table. `FetchOutcome(TextChoices)`: `new`, `nothing_new`,
  `refused`, `not_found`, `http_error`, `network`, `too_large`, `not_a_feed`. `Item`:
  `UniqueConstraint(source, key)`, index on `sort_at`; `url` may be "". Length limits as
  module constants shared with services. Labels Vietnamese (`verbose_name`).
- **Adapter**: `FeedFetcher(Protocol).fetch(url, *, etag, last_modified) ->
  FetchAnswer(status, body, etag, last_modified)`, raising `FetchFailed(outcome)` for
  network errors and `too_large` (read at most 5 MB + 1 byte). `UrlFeedFetcher` uses
  `urllib.request` with the spec's User-Agent, `Accept: application/rss+xml,
  application/atom+xml, application/xml;q=0.9, */*;q=0.8`, timeout 20; an `HTTPError`
  becomes an answer with its status (304 included). `feed_fetcher()` returns it; admin
  and API call `feed_fetcher()` and pass the result to the service.
- **Parsing** (`parsing.py`): `parse_feed(body, *, now) -> ParsedFeed | None` calls
  `feedparser.parse(body)` (bytes, sanitising on; never a URL); `None` when there is no
  `version` and no entries. `html_to_text(text)` in `shared/text.py` with
  `html.parser.HTMLParser` (drop `script`/`style` content, block tags give a space,
  `convert_charrefs=True`), then NFC and blank runs collapsed; a `text/plain` detail is
  only unescaped and collapsed. `cut(text, limit)` adds "…". Key, title, summary, link,
  dates and `sort_at` exactly as Rules → New articles (`calendar.timegm` on the
  `*_parsed` tuple, UTC).
- **Services**: exceptions (`VaultError`, spec texts): `InvalidFeedUrl`,
  `InvalidArticleUrl`, `SummaryTooLong`, `SourceExists`, `PrivateSourceExists`
  (`public_message = PRIVATE_EXACT_MESSAGE`, as `people` `accounts.py`); `ItemNotFound
  (NotFoundError)`. `clean_url(text)` with `urllib.parse.urlsplit`. `fetch_sources`:
  resolve all ids through `selectors` first; network with
  `concurrent.futures.ThreadPoolExecutor(max_workers=8)` calling only
  `fetcher.fetch`; then per source in the request thread, inside
  `transaction.atomic()`: upsert items (`bulk_create` new, `update` `last_seen_at` of
  seen), save `FetchState` (etag and last-modified only from a 200), prune (30 days
  unseen, beyond 500 by `sort_at`). `FetchRun.summary_text()` and
  `SourceResult.message()` give the spec texts. Log `source_id` and outcome only.
  `save_items`, `create_article`, `update_article`, `create_source`, `update_source` as
  the spec, through the vault services like `create_note`.
- **Selectors** as the spec; `list_items` uses `visible_children(owner="source")` and
  annotates `saved` with `Exists` over visible live articles with that `url`;
  `list_sources` annotates `item_count` and joins `fetchstate`.
- **API**: router `feed_router` mounted at `/feed` in `config/api.py`; schemas as the
  spec (`extra="forbid"` on patches); errors through the existing handlers.
- **Admin**: `SourceAdmin`, `ArticleAdmin` (`EntryAdminMixin`, `TaggedEntryForm`, as
  `NoteAdmin`), `ItemAdmin` (view only: `has_add/change/delete_permission` False,
  `search_fields = ("title", "summary")`, `list_per_page = 100`, `date_hierarchy` off,
  `list_filter` = a `SourceFilter` over `list_sources` and `published_at`). Actions
  "Lấy bài mới" (sources) and "Lưu bài" (items) call the services and
  `message_user` the spec texts. The button posts to `fetch-all/` (`get_urls`, CSRF
  form, as `MachineAdmin`), then redirects to the list with the summary message.
  Title column: `format_html` link with `target="_blank" rel="noopener noreferrer"`.
  After saving a new source or a changed address: `fetch_sources([id])` and the result
  line (`messages.WARNING` on a failure).
- **Elsewhere**: `config/settings/base.py`; `pyproject.toml` import-linter containers
  + `apps.feed` and layer `(parsing)` beside `(adapters)`; `backend/tests/
  test_outbox_complete.py` (`feed.source`, `feed.article`: ENTRY; `feed.item`,
  `feed.fetchstate`: NOT_SYNCED "fetched on each machine from the site; the saved copy
  is an Article"; call `create_source`, `update_source`, `save_items`,
  `create_article`, `update_article` in the steps; `fetch_sources` in NOT_WRITES
  "writes local fetch results only", `clean_url` "a check"); `test_migrations.py`;
  `test_api.py` OpenAPI; an autouse fixture in a new `backend/conftest.py` (none exists yet) that replaces
  `apps.feed.adapters.feed_fetcher` with a fake whose `fetch` raises, so no test reaches
  the network; canary fixtures and probes.

## Tests first (one line per rule)
- `clean_url`: http/https with host pass; `ftp:`, `javascript:`, no host, 2 001
  characters, empty refused with the right text (source and article).
- `html_to_text`/parsing (synthetic RSS 2.0 and Atom bytes): tags stripped, entities
  decoded, script dropped, NFC, cut with "…" at 300/600; key fallback id → link → hash;
  empty title → summary start → "(Không có tiêu đề)"; bad link → ""; dates from
  `published`, else `updated`, else none; not a feed → None; an XXE feed (`<!ENTITY x
  SYSTEM "file:///...">`) never reads the file.
- `fetch_sources` with a fake fetcher: first fetch adds all; second adds only new and
  moves `last_seen_at`; 304 → `nothing_new` and conditional headers sent; each
  failure outcome with its exact text and status code; failure keeps old items;
  pruning at 30 days unseen and beyond 500; empty ids → all visible live sources;
  hidden id → not found before any fetch; trashed source skipped; summary line texts
  (none, some failed, no source); no outbox row written.
- Sources: create/update rules, duplicate address (visible → text, hidden → private
  text), no-change no write, PUBLIC refusals, hidden/trashed → 404.
- `save_items`: copies fields and `site` (`www.` dropped); already saved skipped;
  hidden article ignored (second copy in PUBLIC mode); no link counted; message
  variants; NSFW and PRIVATE override copied; hidden item → not found before any
  write.
- Articles: create/update rules and summary limit; `site` recomputed.
- Visibility: hypothesis property over `list_items` (PUBLIC equals items of visible
  live sources); `saved` true only for a visible article.
- Search (article by summary and site; source by name); dedup kinds; export columns.
- HTTP: every route both modes, 404 for hidden equals a random id's; fetch answers the
  same with and without PRIVATE sources; OpenAPI.
- Admin: walk-throughs 1–8 through the services and the admin client (columns,
  messages, button, actions, read-only item list, link attributes, empty texts).
- Canary (spec fixtures; items made with a fake fetcher); owner-text checks;
  `SYNC_TABLE`.

## Risks
- feedparser sanitising and encoding detection run on untrusted bytes; keep it fed with
  bytes only (never a URL, so it never opens a connection or a file itself).
- A slow site holds the admin request up to ~20 s; acceptable for a button (estimate).

## What the owner can use
Nguồn tin, Bài mới and Bài đã lưu in admin, with fetching, saving, tags and ★.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md`, `docs/data-model.md`,
`docs/glossary.md` and the diagrams when closing.

## Review
Round 1 (Claude, 2026-12-15), on `092dc36`. Code and privacy reviews: no blocker; no
privacy leak found.

1. **Important — a feed with more than 500 entries reports old articles as new on every
   fetch** (`backend/apps/feed/services.py:242-266`). `_upsert_items` inserts every
   incoming key not stored and counts it; `_prune_items` then deletes all beyond the
   newest 500, which the next fetch inserts and counts again. Scenario: a 600-entry
   archive feed says "100 bài mới" on every run; undated entries get `sort_at = now`,
   jump to the top of Bài mới and push others out. Fix: before diffing, keep only the
   newest 500 incoming items (by `sort_at`, feed order on ties); `new_count` counts only
   added rows that survive the prune. Test: the same 600-entry feed fetched twice → the
   second run is `nothing_new`, 0.
2. **Important — a feed address with non-ASCII characters always fails as "network"**
   (`backend/apps/feed/adapters.py:52`, `:71-72`; verified: urllib raises
   `UnicodeEncodeError` for `http://…/rss/thời-sự.rss` before connecting). The owner sees
   "Không kết nối được tới trang…" for a reachable site. Fix: pass
   `django.utils.encoding.iri_to_uri(url)` to `Request` (the stored address stays as
   typed). Test: a fake opener or `Request` inspection shows the path percent-encoded.
3. **Important — Bài mới search misses Vietnamese text whose letter case differs**
   (`backend/apps/feed/admin.py:217`, `:224-227`, `:287-288`). `search_fields` becomes
   SQLite `LIKE`, which ignores case for ASCII only, and the term is not NFC: "đà nẵng"
   does not find "Đà Nẵng"; decomposed (NFD) input finds nothing. Fix: a selector
   `search_items(queryset, text)` as `location.selectors.search_provinces`
   (`normalize_name` on both sides over title + " " + summary; empty term → unchanged),
   called from `get_search_results`; drop `search_fields` text matching. Tests: "đà
   nẵng" finds "Đà Nẵng"; an NFD term finds the NFC title; PUBLIC-mode rows only.
4. **Important — the plan's NFC test lines are missing** (`tests/test_parsing.py`,
   `tests/test_entries.py:51-56` uses an already composed address). Add: a parsing test
   with an NFD title and summary (`"Tiếng Việt"`) expecting NFC;
   a `create_source` test with an NFD address stored as NFC (and the duplicate check
   matching its NFC twin).

Nits (fix while there):
- `services.py:56-57`, `:100-105`: `InvalidPublishedAt` is unreachable and its text is
  not in the spec; remove it. `:88-89`, `:130-131`, `:165-166`: unreachable type/key
  branches raise the wrong message; drop them.
- Kết quả of a never-fetched source: admin "—", API "Chưa lấy"; use "Chưa lấy" in both.
- `admin.py:207`: filter "ngày đăng" on `sort_at` (as the order), so undated articles
  appear under Hôm nay / 7 ngày qua.
- `fetch_all_view`: clear the cached search term, so the new articles are shown.
- `services.py:302-303`: a clock stepped back makes every source skip and the run say
  "Chưa có nguồn tin nào…"; drop the `checked_at > now` guard or count such a source.
- `schemas.py:58`: `ArticleIn(SourceIn)` → a shared base or declared fields.
- Canary: tag (shared and PRIVATE-only tag) and favourite the hidden source and article
  in `_feeds`; probe both feed lists with `?favorite=true`, `?tags={ID}`,
  `?tags={SHARED_TAG_ID}&tags={ID}` and add them to `MODULE_LISTS`; give one hidden
  article a marked host (`https://canary-private.test/…`) and a module-search probe for
  it; loop the feed create probes over `{"nsfw": true}` and the override; a `caplog`
  test that a failing fetch of a `CANARY-PRIVATE` source logs no name or address.
