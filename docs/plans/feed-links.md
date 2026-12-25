# Feed: links without tracking parts, corrected headlines

Goal: an article already saved is recognised, and opened, whatever `utm_…` tail its link came with; an unsaved article in Bài mới reads as its site reads now.
Spec: `docs/modules/feed.md` → Rules: Tracking parts, New articles, A corrected article, Saving, Đã lưu; How the owner uses it 3–5; admin texts of Bài đã lưu (help of Link).
No migration, no dependency, no new endpoint, no change of the API's shape or the sync format.

## Change (`backend/apps/feed/`)
- `parsing.py`: `strip_tracking(url: str) -> str`, pure. Works on the text of the query and of the fragment: split on `&`, drop a part whose name (before the first `=`,
  percent-decoded, lower case) is a tracking name, join the rest untouched. Do not decode and encode again. Nothing dropped → return the very same string.
  Names and prefixes in two constants beside it. `_item`: `url` is the stripped `clean_url(link)`; the fallback key without an id is the link without tracking parts (also for a link
  `clean_url` refuses: then the link as it is). An `entry.id` is never changed.
- `services.py`: `check_article_url` returns the stripped link (so the form, the API, `create_article`, `update_article` and `save_items` all get it). `check_source_url` does not strip.
- `services._upsert_items`: for keys already stored and kept, compare title, summary and link with the feed's; write only rows that differ (`bulk_update`), never the ones that are Đã lưu now.
  `UNTITLED`, an empty summary and an empty link never replace an old value. `published_at`, `sort_at`, `first_seen_at` and the count of new articles stay as they are.
  Ask which of the **changed** items are saved (one query, a selector `saved_item_ids(item_ids, *, mode)` built on `_with_item_fields`), not of all 500.
- `models.py`: `ARTICLE_URL_HELP` as in the spec; the error text of `InvalidArticleUrl` does not change.
- `backend/tests/test_outbox_complete.py` lists the functions of `services.py`: add a new name there only if the test asks for it.

## Tests (first)
`test_parsing.py`
- `strip_tracking`, one table: `?utm_source=rss` and `?UTM_Source=x`; `?id=5&utm_medium=a&page=2` → `?id=5&page=2`; `#vn_source=Home&vn_medium=Item-1` → no `#`; both at once; `?zarsrc=30&utm_source=zalo&gidzl=x`;
  `?fbclid=x#phan-2` → `#phan-2`; a name with `%5F` for `_`; a tracking name with no `=`; every name and prefix of the spec's list.
- Unchanged to the letter: `?id=5`, `?ref=home`, `#phan-2`, `?q=utm_source`, `?a=1&&b=%C4%91`, `?`, a link whose **path** holds `utm_source=`, `?myutm_source=1`. Hypothesis: `strip_tracking` twice equals once,
  and a query of names not on the list comes back unchanged.
- A feed entry's link is stored stripped; without an id, the same link with another `utm_campaign` gives the same key; an id with `utm_` in it stays as it is.
`test_fetch.py`
- Replace the old-fields half of `test_second_fetch_keeps_old_fields_…`: a second fetch with the same id and a new title, summary and link → all three taken, `published_at`, `sort_at`, `first_seen_at` kept,
  "Không có bài mới", no outbox row.
- With a newer date in the feed the item keeps its date and its place in `list_items`.
- An empty title and summary, and an empty or refused link, keep the old values, each on its own.
- A saved item keeps title, summary and link when the feed changes all three, and is still ✓; its `Article` is untouched (same `rev`). After the article goes to the trash, the next fetch takes the new text.
- A 304 and a failed fetch change no text. An unchanged feed writes no item text (no `bulk_update`): a query count that does not grow with the number of unchanged items.
`test_items.py`
- An item with `?utm_source=rss` is Đã lưu when the article was saved from another source with `?utm_source=zalo`, and by hand with `#vn_source=Home`; "Lưu bài" on it → "Chưa lưu bài nào. 1 bài đã lưu từ trước, bỏ qua."
- Two items of one batch that differ only in the tail are saved once.
`test_entries.py`: `create_article` and `update_article` store the stripped link; updating with the same link plus a tail writes nothing; a source's address with `utm_` stays as typed.
`test_admin.py` and `test_http.py`: the add form with the VnExpress link of the walk-through saves the short one and shows the new help text; POST and PATCH `/api/feed/articles` answer the short link; the link in Bài mới opens the short one.

## Checks to run
The feed tests, `backend/tests/test_outbox_complete.py`, `test_architecture.py`, `test_owner_text.py`, the light steps of `check.py`.

## Ask-first items
None needed.

## Done when
All tests above pass and only `backend/apps/feed/` (and, if the test asks, `test_outbox_complete.py`) changed.
