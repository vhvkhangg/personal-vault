# Small gaps: places, notes, collections, pictures, feeds, dates

Step 4 of [before-ui.md](../plans/before-ui.md). Adds to [location.md](location.md), [knowledge.md](knowledge.md), [collection.md](collection.md), [media.md](media.md) and
[feed.md](feed.md); where this file differs from them, it wins. Status: [PROGRESS.md](../PROGRESS.md).

## How the owner uses it
Places, notes and sites are made up.
1. **What does it cost?** On "Phở Gió": Giá `50.000 - 80.000` → "50.000 – 80.000 VND" on its page.
2. **What is near?** On "Phở Gió": "Có gì gần đây" → the owner's own places within 3 km, nearest first: "Cà phê Mộc · Quán nước · 350 m · 8 điểm".
   In a town where nothing is saved to start from: Địa điểm → "Gần một chỗ", paste the coordinates of the hotel.
3. **Twenty places at once.** Admin home → "Xuất / nhập dữ liệu" → Địa điểm → "Nhập từ file", as for stories.
4. **Notes that lead to each other.** In "Pha cà phê phin" the owner writes `Xem thêm [[Chọn hạt cà phê]]`. "Xem trình bày" shows the note laid out, the link can be pressed, and "Chọn hạt cà phê" says "Được nhắc tới trong: Pha cà phê phin".
5. **A picture in the text.** On the note: "Thêm ảnh", then at that picture "Chép mã chèn", and paste between two paragraphs: `![Phin nhôm](anh:5d7c1f09ab3e)`. "Xem trình bày" shows it there.
6. **A list that fills itself.** Bộ sưu tập → Thêm: Tên `Truyện HE hay`, Cách xếp mục "Tự đầy theo điều kiện", Loại Truyện, Có đủ các tag `HE`, Điểm từ `8`. Tomorrow's new story with HE and 9 points is in it without a press.
7. **Where is this story?** On the story: "Nằm trong bộ sưu tập: Top truyện cổ trang · Truyện HE hay (tự đầy)".
8. **What the picture shows.** Chú thích `Bàn cạnh cửa sổ` stands under the picture.
9. **Are the pictures all right?** Ảnh → "Kiểm tra ảnh": "120 ảnh. 1 ảnh thiếu trên Google Drive, máy này còn giữ." → "Sửa những ảnh sửa được" → "Đã sửa 1 ảnh."
10. **News already read.** Bài mới shows what is not read yet. Pressing a headline opens the article and takes it off the list. "Đánh dấu tất cả đã đọc" empties the list of the chosen source.
11. **A picture with the news.** Every article whose site gives one has a small picture. "Lưu bài" keeps the picture with the article for good.

## Looked at (2026-12-29)
- Lists by filter: [Karakeep](https://docs.karakeep.app/using-karakeep/lists) keeps hand-made and smart lists apart, stores only the query and works out the members when asked. Taken, all three. Not taken: a typed query; the field syntax comes with step 5 for the whole app.
- Read marks: [Miniflux](https://miniflux.app/docs/api.html) has unread and read, and can mark on opening. Taken.
- Links between notes: Obsidian's `[[…]]`, which the owner knows and the Reader's parser already reads.
- No code copied, no new dependency.

## 1. Places
### Price
`price_low`, `price_high` (whole minor units, as in finance; the second one null for a single price), `currency` (FK, PROTECT). No price: all three empty. A price: the first and the currency are set.
- One box "Giá" and "Tiền tệ" (VND chosen). Reads `45.000`, `50.000 - 80.000`, `50k-80k`, `0`. In a currency without small units `.`, `,` and a space group thousands; in others `.` is the decimal mark and `,` groups. Low ≤ high; the same twice is one price.
  A group is three digits, so `45.00` is refused, not read as 4.500. `k` (thousand) stands on both numbers or on none: `50-80k` is refused instead of becoming 50 to 80.000. No negative price.
- Emptying the box empties the currency. An empty currency is VND; the API keeps the place's own when none is sent. Another currency with the price left as it is keeps the number: 50.000 VND → 50,000.00 USD, 5.000 KWD (five) → 5 VND; 4.50 USD is no price in VND: refused.
- The box shows a saved price grouped as it is typed (`50.000 - 80.000`, `1,250.50`); the API answers the same text.
- Shown "50.000 – 80.000 VND", "1,250.50 USD", `0` as "Miễn phí", in the column Giá of the list too. It is what the owner writes for a person, a ticket or a night; the app adds nothing up.
- List filter "giá", for VND, by the lower price: Miễn phí · Dưới 50.000 · 50.000 – dưới 100.000 · 100.000 – dưới 200.000 · 200.000 – dưới 500.000 · Từ 500.000; only those in use.

### Nearby
Only the owner's own places; nothing is sent anywhere.
- From a place ("Có gì gần đây" on its page), or from typed coordinates (Địa điểm → "Gần một chỗ"). Boxes: Trong vòng 1, **3**, 5, 10, 30 km; Loại; Trạng thái.
- Distance in a straight line (haversine), nearest first, ties by name, at most 100. "350 m" below 1 km (to 10 m), else "2,4 km". The page says "Khoảng cách tính theo đường chim bay."
- From a place with a ward, below: "Cùng phường/xã, chưa có tọa độ", its places without coordinates, by name. Left out when none.
- Typed coordinates are a POST body, never in the address, never stored.

**Coordinates from a link.** The box Tọa độ (here, on the place, in a file) also takes a long Google Maps link: the point after `!3d…!4d…`, else `query=` / `q=`, else the path after `/maps/search/` or `/maps/place/`, with two numbers that both have a decimal point ("7 11" is a name). The centre of the map (`@…`) is not used: it is not the place. Nothing is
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
| Tỉnh/thành | name with or without "Tỉnh", "Thành phố" ("TP", "TP." too) | Hồ Chí Minh |
| Quốc gia | as for stories; empty with a ward or province is Việt Nam | Việt Nam |
| Tọa độ | two numbers or a long Google Maps link | 10.772300, 106.698000 |
| Giá, Tiền tệ | as above; Tiền tệ empty is VND | 50.000 - 80.000 |
| Ghé gần nhất | one date, as on the place | 20/12/2026 |
| Nhận xét | text | Gọi tái nạm. |

- A date sets Đã đến when Trạng thái is empty; "Muốn đến" with a date stays as the file says.
- A prefix that is typed must be right: "Xã Ba Đình" is not "Phường Ba Đình". Inside one province no two wards share a name (checked in the shipped list, 2026-12-29).
- The export gets these same columns: "Địa chỉ" becomes its three parts. It is a table to read, and also has "Cập nhật", which the import refuses; a merged unit keeps its mark there and is not found on import.

## 2. Notes
**Written in Markdown, with Obsidian's syntax** (owner, 2026-12-29). A text copied from Obsidian reads the same on "Xem trình bày".

| Written | Shown |
|:---|:---|
| headings, bold, italic, lists, tables, quotes, code, links, `~~gạch~~` | as in the Reader ([reader.md](reader.md) → Rendering) |
| `[[Tiêu đề]]`, `[[Tiêu đề\|chữ]]`, `[[Tiêu đề#Mục]]` | a link to the note |
| `![[Tiêu đề]]` | the link too, marked "(nhúng)"; the other note's text is not copied in |
| `> [!note] Tiêu đề`, foldable with `-` or `+` | a coloured box |
| `==tô sáng==` | highlighted |
| `- [ ] việc`, `- [x] việc` | ☐, ☑; ticked in the text, not on this page |
| `[^1]` and `[^1]: …`, `^[…]` | a footnote at the end |
| `%% … %%`, the block between `---` at the top | not shown |
| `$…$`, a `mermaid` block | the source as code, until Phase 9 draws them |
| `#tag` in the text | plain text; tags are chosen in the box Tag |

Highlights, tasks and footnotes are new in the shared renderer, so the Reader shows them too (footnotes: `mdit-py-plugins`, already installed; a footnote nobody refers to is not shown; allow-list: `mark` is there, `section` and `sup` with their fixed classes added). Links inside them count as links. The page's help on Nội dung lists these in one line with examples.

**Links.** `[[Tiêu đề]]`, `[[Tiêu đề|chữ hiện ra]]`, `[[Tiêu đề#Mục nhỏ]]`, as in Obsidian. Only to notes. Not inside code.
- Matched as names are compared (case and punctuation do not count, accents do): first the titles, then the other names of notes. A trashed note is not found.
- Shown with the note's title of now when no text is given. None found: grey, "Chưa có ghi chú này". Several with that title: the most recently updated one, and the note's page says so.
- **A changed title breaks no link**: when a note links to the old title (the note itself too), it stays as another name of the note ("Tên khác"), and the owner reads "Giữ tên cũ làm tên khác vì có {n} ghi chú đang liên kết tới." No text of another note is rewritten (it would make conflicts between the two machines). A new note given that old title takes the links over, and so does one that already has it. Known limit: a link written on one machine and the rename made on the other before they synced: the old title is gone, and the link shows "Chưa có ghi chú này".
- `knowledge.NoteLink` (note, normalised target, order) is worked out from the body at every write and received record; local, not synced.

**Pictures in the text.** `![chú thích](anh:<last 12 characters of the picture's id>)`; only pictures of the same note; the text in brackets is shown under it, empty: the picture's own caption.
- Another address (`https://…`) is not loaded, as in the Reader: "Ảnh ngoài app, không tải." A picture in the trash or deleted: "Ảnh này không còn."
- The note's page has the section "Ảnh" of places (`location.md`), each with "Chép mã chèn"; the copied code shows the caption exactly as it was typed, marks such as `*` or `%%` included (known limit: a lone backtick typed before it in the same paragraph can pair with one in the caption). Deleting a picture that stands in the text says so on the confirmation page: "Ảnh này đang nằm trong nội dung ghi chú."

**"Xem trình bày"**: a read-only page of the note, laid out by the Reader's renderer and cleaned by the same allow-list (nh3), extended only by pictures from the app's own address. Below it: "Liên kết tới" and "Được nhắc tới trong", also on the edit page; each left out when empty.

## 3. Collections
**Held in.** Every entry's page shows "Nằm trong bộ sưu tập" with links, by name; a self-filling one with "(tự đầy)"; none: "—". `collection` registers it with the admin kit (Pattern: Registry); `vault` imports nothing.

**Filled by conditions.** "Cách xếp mục" is chosen when the collection is made and then stays: "Tự chọn từng mục" (default) or "Tự đầy theo điều kiện".
- `Collection.rule`: one JSON value, null = by hand; one choice in a conflict, shown there in words. Only the rule is stored and synced; the members are worked out at every look. Its tags count as links of the collection on the conflict and "Bản cũ" pages: a hidden one hides the conflict, one that is gone reads "Tên (đã mất)" ([sync.md](sync.md) → S9a, S9b).

| Condition | An entry fits when |
|:---|:---|
| Loại | it is one of the ticked kinds; none ticked: any kind but collections |
| Có đủ các tag | it has every one |
| Không có các tag | it has none of them |
| Điểm từ | its rating is at least that; one without a rating does not fit |
| Yêu thích | it has ★ |
| Trạng thái | its status is one of the ticked: Muốn đọc/xem, Đang đọc/xem, Đã đọc/xem, Tạm dừng, Bỏ dở, Muốn đến, Đã đến; a kind without a status does not fit |

- All conditions together; at least one is needed. "Xếp theo": **Tên**, Điểm cao trước, Mới thêm trước; ties by name.
- No item is added, removed, numbered or given a note by hand; the table is a read-only list (the page shows the first 200, then "Còn {n} mục nữa."). Trashed entries are left out by themselves.
- A tag that is gone, or that this mode may not see: the list is empty and the page says "Không thấy một tag của điều kiện nên bộ này đang trống. Mở NSFW để xem có lại không, hoặc sửa điều kiện." Never a wider list than asked; the same words for a deleted tag and a hidden one. It also happens without the PIN with a tag made on the other machine that no normal entry has here ([privacy.md](../privacy.md) → which tags show). Saving the form without a new choice keeps the condition as it was; a new choice leaves such a tag out, and the page says so above the conditions: "Lưu điều kiện mới thì tag không thấy bị bỏ ra, danh sách có thể rộng hơn."
- NSFW: a normal one holds normal entries only, an NSFW one NSFW entries only, whatever the conditions; its mark can be changed at any time, as it holds no item.
- Counted, exported and answered like any other. Export: a new column "Điều kiện" ("Truyện · HE · từ 8 điểm").

## 4. Pictures
**Caption.** `Media.caption` ("chú thích"), one line, ≤ 300 characters, "" by default. On the edit page; on the add page one box for all pictures of that upload. Shown under the picture on places and notes, a column of the list, and as the picture's text for a screen reader.
Adding pictures from an entry's page leads back to that page. Captions join the search with step 5.

**"Kiểm tra ảnh"** (Ảnh). Each picture has two files, each in two homes: this machine and Google Drive.
- *At once, on opening*: which files are missing, or have another size than their copy, by names and sizes only. Nothing is downloaded: opening every file on Drive could fetch all of them (up to 20 GB, estimate).
- *"Kiểm tra kỹ"*: opens every file kept on this machine and compares originals with their `sha256`, in the background: "Đang kiểm tra: 340 trên 1.200 ảnh." The result stays until the app closes. One at a time.
- Pictures in the trash, by themselves or with their entry, are looked at too, "(trong thùng rác)".

| Tình trạng | Việc cần làm |
|:---|:---|
| Thiếu / Hỏng trên Google Drive, máy này còn giữ | "Sửa" chép lại lên Google Drive |
| Chưa có / Hỏng trên máy này, Google Drive còn | "Sửa" tải lại về máy này |
| Không có bản nào tốt ở máy này và Google Drive | Mở app ở máy kia, bấm Kiểm tra ảnh ở đó. Không còn ở đâu nữa thì xóa ảnh này, xóa hẳn nó trong Thùng rác, rồi thêm lại. (One in the trash: "… thì xóa hẳn ảnh này trong Thùng rác rồi thêm lại.") |

- A picture less than a day old with no file in either home is not called lost: "Ảnh mới, có thể Google Drive chưa tải xong. Chờ một lát rồi mở lại trang này."
- "Sửa những ảnh sửa được" writes a file only from a copy that opens (an original also has the right `sha256`): the same sealed bytes, whole, then renamed. It replaces a file on Drive only after reading it and finding that it does not open. It runs in the background, one file after the other. This is the one case where the app replaces a file in `PV-Media`; it deletes none (that is [media.md](media.md) → Deleted for good). Not enough room, no folder, sync not on: the messages of [media.md](media.md).
- Nothing wrong: "120 ảnh, không thấy ảnh nào thiếu hay hỏng." Without the PIN only the pictures that mode shows are counted, listed and repaired.
- A file that could not be judged (no key at hand) is never called fine: only "120 ảnh." is said, beside the reason.
- When both copies open and still differ (a file moved by hand), neither is written: "1 ảnh chưa sửa được." Nothing left to do: "Các ảnh này đã ổn, không cần sửa gì."
- Without the PIN a running work has no number, and one started with the PIN always reads "Đang kiểm tra…": "Đang sửa…" beside "không thấy ảnh nào thiếu hay hỏng" would tell of hidden pictures. Known limits: the thorough check takes as long as all pictures need; the sync page's "còn ảnh chưa có trên máy này" speaks of all pictures ([media.md](media.md) → Privacy).

## 5. Feeds
**Read marks.** `Item.read_at` (null = not read), on this machine only, like the articles themselves: the laptop does not know what was read on the desktop.
- Opening an article by its headline marks it read (a small script sends a POST beside the opened tab; without scripts use the action). Saving does not.
- Filter "đã đọc": **Chưa đọc** (what the page opens with), Đã đọc, Tất cả. A search looks through all of them. Actions "Đánh dấu đã đọc", "Đánh dấu chưa đọc".
- Button "Đánh dấu tất cả đã đọc": the articles of the list as filtered now, on all its pages, that were there when the page was drawn. "Đã đánh dấu 37 bài là đã đọc."
- A corrected headline stays read. "Số bài" of a source reads "12 chưa đọc / 53". Empty: "Không còn bài nào chưa đọc. Chọn “Tất cả” để xem lại, hoặc bấm Lấy bài mới từ mọi nguồn."

**Pictures.** `Item.image_url` (≤ 2 000, "" = none): the first of `media:thumbnail`, `media:content` or an enclosure that is a picture, else the first `<img>` of the summary not declared smaller than 50 pixels. Only http and https; an address naming this computer or the local network is dropped. Follows the feed as a corrected headline does.
- *Bài mới*: the browser loads it from the site when the list is on screen, without the app's address (`no-referrer`), only as one scrolls to it. The site then sees that this computer looks at the list, as when an article is opened. Not stored; no network, no picture.
  Settled in the build (2026-12-30): only over `https`, checked by the browser at every redirect too, so that a picture cannot lead it to the router (an `http` address is asked for as `https`; a site without it shows none there);
  without cookies, so that the site does not learn which reader looks; no picture on a host not written in plain ASCII letters; WordPress author faces and emoji are not taken for the picture.
- *"Lưu bài"*: the app loads the picture once and keeps it as the article's main image (`media.add_media`): sealed, on both machines, there also when the site is gone. Same limits as any picture, 20 s, and never from an address that leads to this computer or the local network.
  The article is saved first; a picture that fails takes nothing back: "Đã lưu 2 bài. 1 bài không lưu được ảnh."
- An article added by hand gets no picture by itself. "Bài đã lưu" shows the picture in its list and on its page.

## 6. Dates in the API
One shared type (`shared/api_date.py`) for every date the API takes: text `YYYY-MM-DD`, nothing else. Today `0` and `"0"` are read as 01/01/1970 (tested with the installed Pydantic 2.14.4, 2026-12-29). Refused: "Ngày ghi như 2026-12-29."
- For the inputs of `finance` and `people`; `published_at` of an article, which has a time, takes `YYYY-MM-DD` or `YYYY-MM-DDTHH:MM[:SS]` with an optional zone, never a number ("Ngày ghi như 2026-12-29 hoặc 2026-12-29T08:30.").
- An architecture test refuses a plain `date` or `datetime` in an input schema. The partial date of a place's last visit is text with its own rule ([location.md](location.md) → Rules) and stays.

## API
| Method | Path | Purpose |
|:---|:---|:---|
| POST | `/api/places/nearby` | `{place}` or `{coordinates}`, `radius_km`, `place_type`, `status` → `{places: [{place, distance_m}], same_ward: [place]}` |
| GET | `/api/notes/{id}/page` | `{html, links, backlinks}` |
| GET | `/api/entries/{id}/collections` | `{id, name, filled}` of those holding it |
| GET | `/api/media/check` | The state of the long work, and the quick look when none runs (`counts` null while one does); `message`: how the last one ended, `problem`: why files were not looked at, `more`: lines left out |
| POST | `/api/media/check` · `/api/media/repair` | Start the thorough one · repair |
| POST | `/api/feed/items/read` | `{item_ids, read}` |

Places take and answer `price` (text) and `currency`. Collections take `rule` when made, later only a rule for one that has one. Media take and answer `caption`. Items answer `read` and `image_url`; their list takes `read`.

## Texts
| Where | Help |
|:---|:---|
| Giá | Cho một người, một vé hoặc một đêm. Ví dụ: 45.000 hoặc 50.000 - 80.000. |
| Tọa độ | (as now, then) Dán cả link dài của Google Maps cũng được. |
| Nội dung (note) | Viết bằng markdown, ví dụ: ## Tiêu đề nhỏ, - gạch đầu dòng, **chữ đậm**. Để trống được. Lưu xong, bấm “Xem trình bày” để xem bản đã trình bày. Dùng được cú pháp Obsidian: [[Tiêu đề]] để liên kết sang ghi chú khác, ==tô sáng==, - [ ] việc cần làm, > [!note] khung ghi chú. Chèn ảnh: thêm ảnh trước, rồi bấm “Chép mã chèn”. |
| Cách xếp mục | Tạo xong không đổi được. Tự đầy: app tự đưa vào mọi mục hợp điều kiện. |
| Chú thích | Ví dụ: Bàn cạnh cửa sổ. Tối đa 300 ký tự. (add page: Dùng cho mọi ảnh lần này; sửa từng ảnh sau.) |

| When | Message |
|:---|:---|
| Price | Giá ghi như 45.000 hoặc 50.000 - 80.000, số nhỏ đứng trước. |
| Short map link | Link này không chứa tọa độ. Mở nó trên máy tính, nhấp chuột phải vào đúng điểm rồi chép dòng số đầu tiên. |
| Nearby, the place has no coordinates | Địa điểm này chưa có tọa độ nên chưa đo được khoảng cách. Điền ô Tọa độ rồi thử lại. |
| Nearby, nothing found | Không có địa điểm nào của bạn trong vòng {n} km. Thử chọn xa hơn. |
| Row: ward unknown | Phường/xã: không có “{v}” trong danh sách từ 01/07/2025. Để trống ô này và ghi cả địa chỉ vào Số nhà, đường. |
| Row: ward in several provinces | Phường/xã: “{v}” có ở {names}. Ghi thêm Tỉnh/thành. |
| Row: province unknown | Tỉnh/thành: không có “{v}” trong 34 tỉnh, thành. |
| No condition | Chọn ít nhất một điều kiện. |
| A condition the app does not know, or a tag not seen | Điều kiện không hợp lệ. Hãy tải lại trang rồi chọn lại. |
| More than 50 of one condition | Mỗi điều kiện chọn được tối đa 50 mục. |
| Item into a self-filling one | Bộ này tự đầy theo điều kiện. Sửa điều kiện thay vì thêm mục. |
| By hand to self-filling, or back (API) | Cách xếp mục chọn lúc tạo nên không đổi được. |
| Conditions with “Tự chọn từng mục” | Chọn “Tự đầy theo điều kiện” để dùng các điều kiện này. |
| Nothing fits | Chưa có mục nào hợp điều kiện. |
| Same tag wanted and unwanted | Một tag không thể vừa phải có vừa không được có. |
| Caption too long | Chú thích dài quá 300 ký tự. |
| Thorough check running | Đang kiểm tra rồi. Chờ xong rồi bấm lại. |

## Where it goes
- **Assistant**: a place's text gains the price.
- **Sync**: no new kind of record; new fields on places, collections and pictures. The bundle format version stays; the other machine updates the app first (existing check). `price_low`, `price_high` and `currency` are one choice in a conflict.
- **Migrations** only add: tables, and columns that start empty. No existing row changes.

## Privacy
- Places, notes, sources and articles are never NSFW.
- "Nằm trong bộ sưu tập" and a self-filling list are links and counts: both ends visible, live and of the same mark, else no name, number or gap. Without the PIN an NSFW collection never shows on a page, and no NSFW entry is counted.
- A caption is hidden with its picture. "Kiểm tra ảnh" without the PIN tells nothing of other pictures.
- Coordinates, captions and titles never stand in an address or a log. Downloads of news pictures are logged by the article's id and the error type.
- Leaves the machine: only the requests for news pictures, to the addresses the owner's own sources give.
- Known limit: a public address that belongs to a device at home (IPv6, the router's own) is asked like any other; the feed's author would have to know it.
- Canary: a captioned picture of an NSFW entry, an NSFW self-filling collection and a normal one whose conditions an NSFW entry would meet; probes for every new address, writes included.

## Plans, one after the other
1. Dates in the API. 2. Captions, and back to the entry's page. 3. Price. 4. Nearby, coordinates from a link. 5. Import of places. 6. Notes: links and the laid-out page, then pictures in it.
7. "Nằm trong bộ sưu tập". 8. Collections by conditions. 9. Read marks. 10. Pictures of articles. 11. "Kiểm tra ảnh".

## Not included
New places from Google or another service; the machine's own location; opening hours and a history of visits (owner, 2026-12-29: only the latest visit is kept, [location.md](location.md) → Rules); routes and travel times; links from notes to stories or people; a list with both conditions and hand-picked items; conditions on country, year or words (with the field syntax, step 5);
read marks shared by both machines; the full article in the app; clearing files no picture uses; pictures from `.md` files.

## Decisions (owner, 2026-12-29)
1. Nearby looks only among the owner's own saved places; nothing is sent out.
2. News pictures come from the newspaper's site at every look (it then sees this computer) and are kept when an article is saved.
3. Bài mới opens with unread ones only, a pressed headline counts as read, each machine for itself.
4. The six conditions of a self-filling collection are enough, and it takes no hand-picked item.
5. No list from Google Maps; places come in from the file described above.
6. The price of a place comes in from the import file too (the columns Giá and Tiền tệ).
7. Notes are written in Markdown and take Obsidian's syntax.
8. No opening hours and no history of visits: only the latest visit ([location.md](location.md) → Rules).
