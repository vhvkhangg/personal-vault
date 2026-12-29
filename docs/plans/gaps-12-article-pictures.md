# Plan: pictures of articles

**Goal**: Bài mới shows the picture of each article; "Lưu bài" keeps it.
Spec, read first: `docs/modules/small-gaps.md` → 5. Feeds → "Pictures", Privacy (the last line); `docs/modules/media.md` → adding a picture, its limits. After `gaps-11-read-marks.md` and `gaps-8-note-pictures.md` (the shared box "Ảnh"). Approved by the owner on 2026-12-29: the browser loads them from the newspaper's site; "Lưu bài" downloads one. An additive migration (`Item.image_url`), no dependency.

## Which address
- `feed/parsing.py` `_image_url(entry)`: in this order the first that passes `public_image_url`: `media_thumbnail[].url`; `media_content[]` with `medium` "image", a `type` starting with `image/`, or neither of both; `enclosures[]` with a `type` starting with `image/`; the `<img src>` of summary, then content, without those whose `width` or `height` says less than 50. `html.parser` of the standard library, on at most 200,000 characters. An address without scheme (`//host/…`) takes that of the article's link, else https; other relative ones are dropped.
- `public_image_url(text) -> str`: `clean_url`, and "" for: a user name in it; an IP address that is not `is_global`; a host whose last part is a number or starts with `0x` and that is no plain dotted IPv4 (browsers read `2130706433` and `0x7f.1` as this computer); `localhost`, one-word hosts, and names under `.localhost`, `.local`, `.internal`, `.lan`, `.home.arpa`. A final dot does not help.
- `Item.image_url` (`CharField`, `URL_MAX`, blank): follows the feed in `_update_corrected_items` as the headline does; empty in the feed keeps the old one; the saved ones stay.

## Bài mới
- First column "Ảnh": `<img loading="lazy" referrerpolicy="no-referrer" alt="" width="80">`; a picture that fails to load leaves no broken sign (`feed/read.js` hides it). None: empty. `public_image_url` runs again when it is shown.
- `ItemOut.image_url`.

## Lưu bài
- `feed/adapters.py`: `PictureFetcher` (`Protocol`) and `UrlPictureFetcher.fetch(url) -> bytes`:
  - Its own opener, without proxies, http and https only, the feed's `User-Agent`, `Accept: image/*`, no cookie, no `Referer`.
  - The connection looks the host up, refuses when **any** answer is not `is_global` (IPv4 inside IPv6 too) and connects to an address it has checked, not to the name again (TLS still checks the name). So a name that changes between looking and connecting does not help. Every redirect goes through `public_image_url` and this connection again, at most 5.
  - 20 s for the whole picture, not only between two reads; the size limit of one picture from `media`, read in pieces.
- `services.save_items` stays one transaction for the articles. After its commit `save_pictures(…)` loads them, 8 at once, 60 s for all, then `media.add_media` one after the other (it opens its own transaction: none may be open around it), with the clock of the call. Whatever goes wrong with a picture (site, format, size, no folder, sync not on, time) is counted, logged by article id and error type, and takes nothing back.
- Message: "Đã lưu 2 bài. 1 bài không lưu được ảnh."; an article without `image_url` is not counted. `SaveOut.no_picture`. Admin action and API by the same service.

## Bài đã lưu
- List: a small picture as first column, from the main image, one query for all rows. Page: the shared box "Ảnh" of places and notes with "Thêm ảnh", so a wrong picture can be changed by hand.
- An article added by hand gets none by itself.

## Tests first
- The order of the four places, each alone; small ones skipped; `width="100%"`; broken HTML; no picture; 2,001 characters.
- `public_image_url`: a table with every form above, `http://[::1]/`, `http://[::ffff:10.0.0.1]/`, `http://127.1/`, `http://example.com./`, and good ones with a port and with `é` in the path.
- Fetcher, against a local server with the look-up faked: refused for 127.0.0.1, for a name with one good and one local answer, for a redirect to a local one, for `file:`; the look-up runs once per connection; too large; slow drip over 20 s (fake clock); a status that is not 200.
- Saving: with a picture (main image, sealed, outbox rows as from a hand-added one); each failure keeps the article and says so; the same article twice; no transaction open when the fetcher is called; two articles with the same picture.
- Page: attributes of the image, `"` in the address, none for a local address already stored; fixed number of queries on both lists.
- Logs hold no address and no title. Migration forward and back; canary with `-k "feed or media"`; tests never reach a network.

## Checks to run
`backend/apps/{feed,media}/tests`, `backend/tests/test_migrations.py`, `test_architecture.py`, `test_owner_text.py`; the canary scan as above; the light `check.py` steps.

## Done when
A feed with pictures shows them, and a saved article shows its picture with the network off. A behaviour the spec leaves open: stop and report.
