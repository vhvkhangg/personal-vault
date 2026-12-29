# Small gaps: places, notes, collections, pictures, feeds, dates

Step 4 of [before-ui.md](../plans/before-ui.md). Adds to [location.md](location.md), [knowledge.md](knowledge.md), [collection.md](collection.md), [media.md](media.md) and
[feed.md](feed.md); where this file differs from them, it wins. Status: [PROGRESS.md](../PROGRESS.md).

## How the owner uses it
Places, notes and sites are made up.
1. **A second visit.** On "Phở Gió": "Thêm lần ghé" → Ngày `20/12/2026`, Cảm nhận `Đông, chờ 15 phút. Nước dùng vẫn ngon.` Back on the place: "2 lần, gần nhất 20/12/2026", and one line per visit, newest first.
2. **Been there at last.** "Hồ Tuyền Lâm" is Muốn đến. Adding a visit (`2026`) sets it to Đã đến by itself.
3. **Is it open?** Giờ mở cửa `T2-T6 7:00-14:00, 17:00-22:00; T7, CN 8:00-23:00`, Giá `50.000 - 80.000`. The place shows the seven days as the app understood them, and on a Monday at 15:00 "Đang đóng, mở lại 17:00".
4. **What is near?** On "Phở Gió": "Có gì gần đây" → the owner's own places within 3 km, nearest first: "Cà phê Mộc · Quán nước · 350 m · Đang mở, đến 22:30 · 8 điểm".
   In a town where nothing is saved to start from: Địa điểm → "Gần một chỗ", paste the coordinates of the hotel.
5. **Twenty places at once.** Admin home → "Xuất / nhập dữ liệu" → Địa điểm → "Nhập từ file", as for stories.
6. **Notes that lead to each other.** In "Pha cà phê phin" the owner writes `Xem thêm [[Chọn hạt cà phê]]`. "Xem trình bày" shows the note laid out, the link can be pressed, and "Chọn hạt cà phê" says "Được nhắc tới trong: Pha cà phê phin".
7. **A picture in the text.** On the note: "Thêm ảnh", then at that picture "Chép mã chèn", and paste between two paragraphs: `![Phin nhôm](anh:5d7c1f09ab3e)`. "Xem trình bày" shows it there.
8. **A list that fills itself.** Bộ sưu tập → Thêm: Tên `Truyện HE hay`, Cách xếp mục "Tự đầy theo điều kiện", Loại Truyện, Có đủ các tag `HE`, Điểm từ `8`. Tomorrow's new story with HE and 9 points is in it without a press.
9. **Where is this story?** On the story: "Nằm trong bộ sưu tập: Top truyện cổ trang · Truyện HE hay (tự đầy)".
10. **What the picture shows.** Chú thích `Bàn cạnh cửa sổ` stands under the picture.
11. **Are the pictures all right?** Ảnh → "Kiểm tra ảnh": "120 ảnh. 1 ảnh thiếu trên Google Drive, máy này còn giữ." → "Sửa những ảnh sửa được" → "Đã sửa 1 ảnh."
12. **News already read.** Bài mới shows what is not read yet. Pressing a headline opens the article and takes it off the list. "Đánh dấu tất cả đã đọc" empties the list of the chosen source.
13. **A picture with the news.** Every article whose site gives one has a small picture. "Lưu bài" keeps the picture with the article for good.

## Looked at (2026-12-29)
- Opening hours: [OpenStreetMap's format](https://wiki.openstreetmap.org/wiki/Key:opening_hours/specification). Taken: ranges past midnight (`18:00-02:00`), a later part replaces an earlier one for its days. Not taken: holidays, seasons, weeks (nobody types them by hand).
- Lists by filter: [Karakeep](https://docs.karakeep.app/using-karakeep/lists) keeps hand-made and smart lists apart, stores only the query and works out the members when asked. Taken, all three. Not taken: a typed query; the field syntax comes with step 5 for the whole app.
- Read marks: [Miniflux](https://miniflux.app/docs/api.html) has unread and read, and can mark on opening. Taken.
- Visits: AdventureLog keeps a history of visits with dates and notes for a place (its exact tables not checked).
- Links between notes: Obsidian's `[[…]]`, which the owner knows and the Reader's parser already reads.
- No code copied, no new dependency.

## 1. Places
### Visits
**`location.Visit`** ("lần ghé"), its own sync record as a chapter is ([work-parts.md](work-parts.md) → Data): `place` FK CASCADE, `visited_on` (partial date, as reading runs), `note` ("cảm nhận", ≤ 2 000 characters, NFC, LF, trimmed), `rev`.
- A date or a note is required, not both. Dates as `20/12/2026`, `12/2026` or `2026`, from 1900 to today. Two visits on one day are fine.
- Adding a visit to a place that is Muốn đến or has no status sets Đã đến. Nothing else changes the status: not editing or removing a visit; and Đã đến needs no visit.
- Order: newest first (by the earliest day the date can mean), undated last, then newest added.
- No trash: deleting is for good after the usual confirmation page; "Bản cũ" still finds it (named "Phở Gió – lần ghé 20/12/2026").

### Opening hours
`Place.hours`, one text, read by a pure parser (`opening_hours.py`); ≤ 500 characters, checked before anything else.
- Parts separated by `;` or a new line. A part: days (left out = every day), then `nghỉ`, `cả ngày` or 1 to 3 ranges separated by commas.
- Days: `T2` … `T7`, `CN`, also `thứ 2`, `thứ hai`, `chủ nhật`; ranges `T2-T6`, also over the week's end `T7-T2`; lists `T7, CN`. Times: `7:00`, `7h`, `7h30`, `07.30`, up to `24:00`; `-`, `–` and `đến` between them. Any case.
- A later part replaces an earlier one for its days: `8:00-22:00; T3 nghỉ`. **A day that no part names is closed**; the seven shown days let the owner see that.
- An end at or before the start runs into the next day. The same start and end, or ranges of one day that overlap, are refused.
- Stored in one form: `T2-T6 07:00-14:00, 17:00-22:00; T7-CN 08:00-23:00`.
- Shown now, in Vietnam time, only for a place in Việt Nam or without a country: "Đang mở, đến 22:00", "Đang mở cả ngày", "Đang đóng, mở lại 17:00", "Đang đóng, mở lại thứ hai 07:00"; always closed: "Đang nghỉ". Abroad only the seven days.
- Known limit: Tết and holidays are not known.

### Price
`price_low`, `price_high` (whole minor units, as in finance; the second one null for a single price), `currency` (FK, PROTECT). No price: all three empty. A price: the first and the currency are set.
- One box "Giá" and "Tiền tệ" (VND chosen). Reads `45.000`, `50.000 - 80.000`, `50k-80k`, `0`. In a currency without small units `.`, `,` and a space group thousands; in others `.` is the decimal mark and `,` groups. Low ≤ high; the same twice is one price.
- Shown "50.000 – 80.000 VND", `0` as "Miễn phí". It is what the owner writes for a person, a ticket or a night; the app adds nothing up.
- List filter "giá", for VND, by the lower price: Miễn phí · Dưới 50.000 · 50.000 – dưới 100.000 · 100.000 – dưới 200.000 · 200.000 – dưới 500.000 · Từ 500.000; only those in use.

### Nearby
Only the owner's own places; nothing is sent anywhere.
- From a place ("Có gì gần đây" on its page), or from typed coordinates (Địa điểm → "Gần một chỗ"). Boxes: Trong vòng 1, **3**, 5, 10, 30 km; Loại; Trạng thái; "Chỉ chỗ đang mở" (a place without hours, or abroad, is then left out).
- Distance in a straight line (haversine), nearest first, ties by name, at most 100. "350 m" below 1 km (to 10 m), else "2,4 km". The page says "Khoảng cách tính theo đường chim bay."
- From a place with a ward, below: "Cùng phường/xã, chưa có tọa độ", its places without coordinates, by name. Left out when none.
- Typed coordinates are a POST body, never in the address, never stored.

**Coordinates from a link.** The box Tọa độ (here, on the place, in a file) also takes a long Google Maps link: the point after `!3d…!4d…`, or `query=` / `q=` with two numbers. The centre of the map (`@…`) is not used: it is not the place. Nothing is
opened to read it. (The `!3d` part is not documented by Google: inference from real links; a link without it gets the message below.) ≤ 2 000 characters, checked first.

### Import and export
Module `places`, the shared import ([portability.md](portability.md)); dedup by name, "Đã có" unticked. Only Tên is required.

| Column | Value | Example |
|:---|:---|:---|
| Tên, Tên khác, Tag, Điểm, Yêu thích | as for stories | Phở Gió |
| Loại | the eight types | Quán ăn |
| Trạng thái | Muốn đến, Đã đến | Đã đến |
| Số nhà, đường | text ≤ 200; an old address with quận/huyện goes here whole | 12 Hoa Sữa |
| Phường/xã | name with or without "Phường", "Xã", "Đặc khu", from the official list | Bến Thành |
| Tỉnh/thành | name with or without "Tỉnh", "Thành phố" | Hồ Chí Minh |
| Quốc gia | as for stories; empty with a ward or province is Việt Nam | Việt Nam |
| Tọa độ | two numbers or a long Google Maps link | 10.772300, 106.698000 |
| Giờ mở cửa, Giá, Tiền tệ | as above; Tiền tệ empty is VND | T2-CN 7:00-22:00 |
| Lần ghé | dates separated by `;`, without notes | 2025; 20/12/2026 |
| Nhận xét | text | Gọi tái nạm. |

- Visits set the status as above when Trạng thái is empty; "Muốn đến" with a visit stays as the file says.
- The export gets these same columns: "Địa chỉ" becomes its three parts, and "Lần ghé" also holds the notes there ("20/12/2026: Đông."), so it is read back without them; reading back everything is step 8.

## 2. Notes
**Links.** `[[Tiêu đề]]`, `[[Tiêu đề|chữ hiện ra]]`, `[[Tiêu đề#Mục nhỏ]]`, as in Obsidian. Only to notes. Not inside code.
- Matched as names are compared (case and punctuation do not count, accents do): first the titles, then the other names of notes. A trashed note is not found.
- Shown with the note's title of now when no text is given. None found: grey, "Chưa có ghi chú này". Several with that title: the most recently updated one, and the note's page says so.
- **A changed title breaks no link**: when another note links to the old title, it stays as another name of the note ("Tên khác"), and the owner reads "Giữ tên cũ làm tên khác vì có {n} ghi chú đang liên kết tới." No text of another note is rewritten (it would make conflicts between the two machines). A new note given that old title takes the links over.
- `knowledge.NoteLink` (note, normalised target, order) is worked out from the body at every write and received record; local, not synced.

**Pictures in the text.** `![chú thích](anh:<last 12 characters of the picture's id>)`; only pictures of the same note; the text in brackets is shown under it, empty: the picture's own caption.
- Another address (`https://…`) is not loaded, as in the Reader: "Ảnh ngoài app, không tải." A picture deleted since: "Ảnh này không còn."
- The note's page has the section "Ảnh" of places (`location.md`), each with "Chép mã chèn". Deleting a picture that stands in the text says so on the confirmation page: "Ảnh này đang nằm trong nội dung ghi chú."

**"Xem trình bày"**: a read-only page of the note, laid out by the Reader's renderer and cleaned by the same allow-list (nh3), extended only by pictures from the app's own address. Below it: "Liên kết tới" and "Được nhắc tới trong", also on the edit page; each left out when empty.

## 3. Collections
**Held in.** Every entry's page shows "Nằm trong bộ sưu tập" with links, by name; a self-filling one with "(tự đầy)"; none: "—". `collection` registers it with the admin kit (Pattern: Registry); `vault` imports nothing.

**Filled by conditions.** "Cách xếp mục" is chosen when the collection is made and then stays: "Tự chọn từng mục" (default) or "Tự đầy theo điều kiện".
- `Collection.rule`: one JSON value, null = by hand; one choice in a conflict, shown there in words. Only the rule is stored and synced; the members are worked out at every look.

| Condition | An entry fits when |
|:---|:---|
| Loại | it is one of the ticked kinds; none ticked: any kind but collections |
| Có đủ các tag | it has every one |
| Không có các tag | it has none of them |
| Điểm từ | its rating is at least that; one without a rating does not fit |
| Yêu thích | it has ★ |
| Trạng thái | its status is one of the ticked: Muốn đọc/xem, Đang đọc/xem, Đã đọc/xem, Tạm dừng, Bỏ dở, Muốn đến, Đã đến; a kind without a status does not fit |

- All conditions together; at least one is needed. "Xếp theo": **Tên**, Điểm cao trước, Mới thêm trước; ties by name.
- No item is added, removed, numbered or given a note by hand; the table is a read-only list. Trashed entries are left out by themselves.
- A tag that is gone, or that this mode may not see: the list is empty and the page says "Không thấy một tag của điều kiện nên bộ này đang trống. Sửa điều kiện để chọn lại." Never a wider list than asked. Saving the form without a new choice keeps the condition as it was.
- NSFW: a normal one holds normal entries only, an NSFW one NSFW entries only, whatever the conditions; its mark can be changed at any time, as it holds no item.
- Counted, exported and answered like any other. Export: a new column "Điều kiện" ("Truyện · HE · từ 8 điểm").

## 4. Pictures
**Caption.** `Media.caption` ("chú thích"), one line, ≤ 300 characters, "" by default. On the edit page; on the add page one box for all pictures of that upload. Shown under the picture on places and notes, a column of the list, and as the picture's text for a screen reader.
Adding pictures from an entry's page leads back to that page. Captions join the search with step 5.

**"Kiểm tra ảnh"** (Ảnh). Each picture has two files, each in two homes: this machine and Google Drive.
- *At once, on opening*: which files are missing, or have another size than their copy, by names and sizes only. Nothing is downloaded: opening every file on Drive could fetch all of them (up to 20 GB, estimate).
- *"Kiểm tra kỹ"*: opens every file kept on this machine and compares originals with their `sha256`, in the background: "Đang kiểm tra: 340 trên 1.200 ảnh." The result stays until the app closes. One at a time.
- Pictures of trashed entries are looked at too, "(trong thùng rác)".

| Tình trạng | Việc cần làm |
|:---|:---|
| Thiếu / Hỏng trên Google Drive, máy này còn giữ | "Sửa" chép lại lên Google Drive |
| Chưa có / Hỏng trên máy này, Google Drive còn | "Sửa" tải lại về máy này |
| Không có bản nào tốt ở máy này và Google Drive | Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. Không còn ở đâu nữa thì xóa ảnh này rồi thêm lại. |

- "Sửa những ảnh sửa được" writes a file only from a copy that opens (an original also has the right `sha256`): the same sealed bytes, whole, then renamed. This is the one case where the app replaces a file in `PV-Media`; it still deletes none. Not enough room, no folder, sync not on: the messages of [media.md](media.md).
- Nothing wrong: "120 ảnh, không thấy ảnh nào thiếu hay hỏng." Without the PIN only the pictures that mode shows are counted, listed and repaired.

## 5. Feeds
**Read marks.** `Item.read_at` (null = not read), on this machine only, like the articles themselves: the laptop does not know what was read on the desktop.
- Opening an article by its headline marks it read (a small script sends a POST beside the opened tab; without scripts use the action). Saving does not.
- Filter "đã đọc": **Chưa đọc** (what the page opens with), Đã đọc, Tất cả. A search looks through all of them. Actions "Đánh dấu đã đọc", "Đánh dấu chưa đọc".
- Button "Đánh dấu tất cả đã đọc": the articles of the list as filtered now, on all its pages, that were there when the page was drawn. "Đã đánh dấu 37 bài là đã đọc."
- A corrected headline stays read. "Số bài" of a source reads "12 chưa đọc / 53". Empty: "Không còn bài nào chưa đọc. Chọn “Tất cả” để xem lại, hoặc bấm Lấy bài mới từ mọi nguồn."

**Pictures.** `Item.image_url` (≤ 2 000, "" = none): the first of `media:thumbnail`, `media:content` or an enclosure that is a picture, else the first `<img>` of the summary not declared smaller than 50 pixels. Only http and https; an address naming this computer or the local network is dropped. Follows the feed as a corrected headline does.
- *Bài mới*: the browser loads it from the site when the list is on screen, without the app's address (`no-referrer`), only as one scrolls to it. The site then sees that this computer looks at the list, as when an article is opened. Not stored; no network, no picture.
- *"Lưu bài"*: the app loads the picture once and keeps it as the article's main image (`media.add_media`): sealed, on both machines, there also when the site is gone. Same limits as any picture, 20 s, and never from an address that leads to this computer or the local network.
  The article is saved first; a picture that fails takes nothing back: "Đã lưu 2 bài. 1 bài không lưu được ảnh."
- An article added by hand gets no picture by itself. "Bài đã lưu" shows the picture in its list and on its page.

## 6. Dates in the API
One shared type (`shared/api_date.py`) for every date the API takes: text `YYYY-MM-DD`, nothing else. Today `0` and `"0"` are read as 01/01/1970 (tested with the installed Pydantic 2.14.4, 2026-12-29). Refused: "Ngày ghi như 2026-12-29."
- For the inputs of `finance` and `people`; `published_at` of an article, which has a time, takes `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM[:SS]` with an optional zone, never a number.
- An architecture test refuses a plain `date` or `datetime` in an input schema. Partial dates (runs, visits) are text with their own rule and stay.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| GET, POST | `/api/places/{id}/visits` | The visits in order; add `{visited_on, note}` |
| PATCH, DELETE | `/api/visits/{visit_id}` | Change, remove |
| POST | `/api/places/nearby` | `{place}` or `{coordinates}`, `radius_km`, `place_type`, `status`, `open_now` → `{places: [{place, distance_m, open_text}], same_ward: [place]}` |
| GET | `/api/notes/{id}/page` | `{html, links, backlinks}` |
| GET | `/api/entries/{id}/collections` | `{id, name, filled}` of those holding it |
| GET | `/api/media/check` | The quick look, and the state of the thorough one |
| POST | `/api/media/check` · `/api/media/repair` | Start the thorough one · repair |
| POST | `/api/feed/items/read` | `{item_ids, read}` |

Places take and answer `hours`, `price` (text), `currency`; they also answer `week` (seven texts) and `open_text`. Collections take `rule` when made, later only a rule for one that has one. Media take and answer `caption`. Items answer `read` and `image_url`; their list takes `read`.

## Texts
| Where | Help |
|:---|:---|
| Ngày (visit) | Ví dụ: 20/12/2026, 12/2026 hoặc 2026. Để trống nếu không nhớ. |
| Cảm nhận | Ví dụ: Đông, chờ 15 phút. Nước dùng vẫn ngon. |
| Giờ mở cửa | Ví dụ: 7:00-22:00 (mọi ngày), hoặc T2-T6 7:00-14:00, 17:00-22:00; T7, CN 8:00-23:00. Ngày không ghi là ngày nghỉ. |
| Giá | Cho một người, một vé hoặc một đêm. Ví dụ: 45.000 hoặc 50.000 - 80.000. |
| Tọa độ | (as now, then) Dán cả link dài của Google Maps cũng được. |
| Nội dung (note) | (as now, then) Liên kết sang ghi chú khác: [[Tiêu đề]]. Chèn ảnh: thêm ảnh trước, rồi bấm “Chép mã chèn”. |
| Cách xếp mục | Tạo xong không đổi được. Tự đầy: app tự đưa vào mọi mục hợp điều kiện. |
| Chú thích | Ví dụ: Bàn cạnh cửa sổ. Tối đa 300 ký tự. (add page: Dùng cho mọi ảnh lần này; sửa từng ảnh sau.) |

| When | Message |
|:---|:---|
| Visit without both | Ghi ngày hoặc cảm nhận. |
| Visit date | Ngày ghi như 20/12/2026, 12/2026 hoặc 2026, từ năm 1900 đến hôm nay. |
| Visit note too long | Cảm nhận dài quá 2 000 ký tự. |
| Hours | Chưa đọc được giờ mở cửa ở chỗ “{part}”. Ghi như 7:00-22:00 hoặc T2-T6 7:00-14:00, 17:00-22:00; T7, CN nghỉ. |
| Hours too long | Giờ mở cửa dài quá 500 ký tự. |
| Price | Giá ghi như 45.000 hoặc 50.000 - 80.000, số nhỏ đứng trước. |
| Short map link | Link này không chứa tọa độ. Mở nó trên máy tính, nhấp chuột phải vào đúng điểm rồi chép dòng số đầu tiên. |
| Nearby, the place has no coordinates | Địa điểm này chưa có tọa độ nên chưa đo được khoảng cách. Điền ô Tọa độ rồi thử lại. |
| Nearby, nothing found | Không có địa điểm nào của bạn trong vòng {n} km. Thử chọn xa hơn. |
| Row: ward unknown | Phường/xã: không có “{v}” trong danh sách từ 01/07/2025. Để trống ô này và ghi cả địa chỉ vào Số nhà, đường. |
| Row: ward in several provinces | Phường/xã: “{v}” có ở {names}. Ghi thêm Tỉnh/thành. |
| Row: province unknown | Tỉnh/thành: không có “{v}” trong 34 tỉnh, thành. |
| No condition | Chọn ít nhất một điều kiện. |
| Item into a self-filling one | Bộ này tự đầy theo điều kiện. Sửa điều kiện thay vì thêm mục. |
| Same tag wanted and unwanted | Một tag không thể vừa phải có vừa không được có. |
| Caption too long | Chú thích dài quá 300 ký tự. |
| Thorough check running | Đang kiểm tra rồi. Chờ xong rồi bấm lại. |

## Where it goes
- **Search**: notes of visits join the place's search document, rebuilt also when a visit arrives by sync. **Assistant**: a place's text gains hours, price and visits.
- **Sync**: one new kind of record, `location.visit` ("Lần ghé"); new fields on places, collections and pictures. The bundle format version stays; the other machine updates the app first (existing check). `price_low`, `price_high` and `currency` are one choice in a conflict.
- **Migrations** only add: tables, and columns that start empty. No existing row changes.

## Privacy
- Places, notes, sources and articles are never NSFW. A visit is hidden with its place (`visible_children`), in the trash too.
- "Nằm trong bộ sưu tập" and a self-filling list are links and counts: both ends visible, live and of the same mark, else no name, number or gap. Without the PIN an NSFW collection never shows on a page, and no NSFW entry is counted.
- A caption is hidden with its picture. "Kiểm tra ảnh" without the PIN tells nothing of other pictures.
- Coordinates, captions and titles never stand in an address or a log. Downloads of news pictures are logged by the article's id and the error type.
- Leaves the machine: only the requests for news pictures, to the addresses the owner's own sources give.
- Canary: a visit, a captioned picture of an NSFW entry, an NSFW self-filling collection and a normal one whose conditions an NSFW entry would meet; probes for every new address, writes included.

## Plans, one after the other
1. Dates in the API. 2. Captions, and back to the entry's page. 3. Visits. 4. Hours and price. 5. Nearby, coordinates from a link. 6. Import of places. 7. Notes: links and the laid-out page, then pictures in it.
8. "Nằm trong bộ sưu tập". 9. Collections by conditions. 10. Read marks. 11. Pictures of articles. 12. "Kiểm tra ảnh".

## Not included
New places from Google or another service; the machine's own location; pictures of one visit; routes and travel times; public holidays; links from notes to stories or people; a list with both conditions and hand-picked items; conditions on country, year or words (with the field syntax, step 5);
read marks shared by both machines; the full article in the app; clearing files no picture uses; pictures from `.md` files.

## Questions
Sent to the owner on 2026-12-29; "ok" accepts the text above as it stands.
1. Nearby: only their own saved places, or also new ones from Google (a key, possibly money, the position sent out)? Proposed: their own.
2. News pictures come from the newspaper's site at every look, and are kept when an article is saved. Allowed? Proposed: yes.
3. Bài mới opens with unread ones only, a pressed headline counts as read, each machine for itself. Proposed: yes.
4. Are the six conditions of a self-filling collection enough, and is it fine that it takes no hand-picked item? Proposed: yes.
5. Is there a list saved in Google Maps to bring in? Proposed: no; then only the file described above. (Sources disagree on whether Google's file holds coordinates, so one real file would have to be looked at first.)
