# Plan: read marks on Bài mới

**Goal**: Bài mới opens with what has not been read; opening an article marks it.
Spec, read first: `docs/modules/small-gaps.md` → 5. Feeds → "Read marks", API (`/api/feed/items/read`, the last paragraph); `docs/modules/feed.md` → the parts on Bài mới and its search. Approved: an additive migration (`Item.read_at`). Nothing is synced.

## Code
- `Item.read_at`: `DateTimeField("đọc lúc", null=True, blank=True)`. A corrected headline, a new fetch and a 304 leave it alone; a source whose address changed starts again with its new articles.
- `feed/services.py`: `mark_items(item_ids, *, mode, read, now) -> int` (how many changed; an id not seen by this mode, or gone → `ItemNotFound`, nothing written; at most 1,000 ids) and `mark_all_read(items: QuerySet, *, newest: UUID, now) -> int`: the unread ones of `items` with `id <= newest`. The ids are time-ordered and made inside the fetch's transaction, so "newest id when the page was drawn" is exact; `first_seen_at` is not (it is taken before the site answers).
- `feed/selectors.py`: `list_items(…, read: bool | None = None)`; `list_sources` with the unread count beside `item_count`, in the same query.
- Admin, `ItemAdmin`:
  - Filter "đã đọc" (`da-doc=chua`, `roi`, `tat-ca`), first in the list, every choice with its own address. No value: Chưa đọc, but while a search is on Tất cả; the choice in force is the marked one. An unknown value shows nothing.
  - Column "Đã đọc" (✓). Actions "Đánh dấu đã đọc", "Đánh dấu chưa đọc": "Đã đánh dấu 3 bài là đã đọc." / "… là chưa đọc."
  - Button "Đánh dấu tất cả đã đọc" beside "Lấy bài mới…", only when the list has an unread one: a form that posts to `mark-read/?<the filters of the page>` with `newest` and **the search text of the page** in the body. The cached search ends after 10 minutes or changes in another tab: reading it here would mark articles nobody saw. The list is made by the admin's own `ChangeList`, so filters mean the same in both. "Đã đánh dấu 37 bài là đã đọc." / none: "Không có bài nào cần đánh dấu." Back to the same list.
  - Empty list of unread: the spec's text; no article at all: the present one.
  - `feed/static/feed/read.js`: a click or a middle click on a headline sends `POST /api/feed/items/read` with `keepalive` and the CSRF token, puts the ✓ in the row and never holds the opening back. The row stays until the page is loaded again.
- `SourceAdmin` "Số bài": "12 chưa đọc / 53".
- API: `POST /api/feed/items/read` `{item_ids, read}` → `{changed}`; `ItemOut.read`; `read` in the filters of the list (none: all, as today).
- Dates out of range, found on the way: `published_at` "0001-01-01" or "9999-12-31T23:59-07:00" answers 500 today. One rule in `feed/services.py` for form and API: outside the years 1900 to 2100 → "Ngày đăng phải từ năm 1900 đến năm 2100." In `parsing.py` such a date is no date (the article sorts by when it was found).

## Tests first
- Marks both ways, twice (0 changed), an unknown id among good ones writes nothing; a corrected headline, a fetch and a 304 keep the mark; a moved source.
- The page: opens with unread, each choice, with a search and no choice → all; unknown value; both empty texts; the counts of a source, a fixed number of queries for 30 sources.
- "Tất cả đã đọc": over two pages; with each filter; with a search whose cache is gone or changed meanwhile; an article fetched after the page was drawn stays unread, also when its fetch began before; GET refused (405); without the right to view 403.
- API: the answer, 404, 1,001 ids, `read` missing. Dates: form, API and a feed with the years 1, 1899, 1900, 2100, 2101, 9999.
- Migration forward and back; canary probe for the new address; `test_outbox_complete.py` stays green (`Item` is local already).

## Checks to run
`backend/apps/feed/tests`, `backend/tests/test_migrations.py`, `test_architecture.py`, `test_owner_text.py`, `test_api.py`; the canary scan with `-k feed`; the light `check.py` steps.

## Done when
Opening a headline and loading the list again leaves that article out. A behaviour the spec leaves open: stop and report.
