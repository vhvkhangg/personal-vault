# Report periods, budgets, repeats and bank e-mails

The second part of `finance`, built on wallets, categories, transactions, the report, possible duplicates and wallet checks
([finance.md](finance.md)). Status: [PROGRESS.md](../PROGRESS.md).

## Purpose
Less typing and no surprises: most payments come in by themselves from the bank's e-mails, what repeats is not forgotten, and the owner sees in time when a category costs more than planned.

## How the owner uses it
1. **A year.** Giao dịch → "Báo cáo" → Kiểu "Năm", `2026`, "Xem". Thu, Chi, Chênh lệch of the whole year, the categories, every wallet at the start and the end, and below "Từng tháng" with January to December.
2. **The week of a trip.** Kiểu "Tuần", Ngày `25/12/2026`: the report of 21/12/2026 – 27/12/2026. "Kỳ trước" goes one week back.
3. **A budget.** Giao dịch → "Ngân sách". December 2026: in the row Ăn uống the owner types `3000000`, in Ăn uống › Cà phê `500000`, "Lưu". The row now reads "Đã chi 1 200 000 · Còn 1 800 000". January, February… have the same budget without typing it again.
4. **Tết.** In "Tháng 02/2027" the owner types `5000000` for Quà tặng, chooses "Chỉ tháng này" and saves. March is back to what it was.
5. **Too much.** The owner enters a dinner of 900 000. Under the usual message: "Ăn uống tháng 12/2026: đã chi 3 150 000 trên 3 000 000 VND, vượt 150 000." The admin home page says "Vượt ngân sách tháng này: Ăn uống."
6. **Rent.** Giao dịch → "Khoản lặp lại" → Thêm: Tên `Tiền nhà`, Chi, Ví "Ngân hàng A", `4000000`, "Chi · Nhà ở", lặp lại "Mỗi tháng", ngày đầu tiên 05/01/2027. On 05/01 the home page says "1 khoản cần xem lại." The page has the row
   "05/01/2027 · Tiền nhà · 4 000 000", with "Ghi". One press and it is a transaction of 05/01/2027.
7. **Electricity, never the same amount.** The repeat has no Số tiền. On the day the owner types `612000` in the row and presses "Ghi".
8. **The bank's e-mail was faster.** The rent was already entered from the e-mail. Under the row: "Đã có giao dịch giống vậy: 05/01/2027 · 4 000 000 VND · Tiền nhà tháng 1", with "Là giao dịch này". One press; nothing is entered twice.
9. **The first coffee by card.** The e-mail says 45 000 VND at "HIGHLANDS COFFEE", card ending 4321. "Cần xem lại" asks once "Số cuối 4321 là ví nào?"; the owner picks Ngân hàng A. In the row they choose "Chi · Ăn uống › Cà phê", "Lần sau tự ghi" is ticked already, "Ghi các dòng đã chọn".
10. **The second coffee.** It is in Giao dịch within 15 minutes, category included. The owner does nothing.
11. **A transfer to a friend.** "NGUYEN VAN A · chuyen tien an trua", 150 000. The owner chooses Ăn uống and leaves "Lần sau tự ghi" empty: the next transfer to this person may be for something else, so it asks again.
12. **Topping up MoMo.** The owner chooses "Chuyển đến: MoMo" once, with the tick. Later ones are entered as transfers, never as Chi.
13. **A shop abroad.** The e-mail says only `-12.34 USD`. The row reads "12.34 USD", and Số tiền is filled in with 315 000, worked out from the last payment to that shop. The owner puts in what the bank app shows, 314 600, and enters it.
14. **Not a purchase.** "Bỏ qua" on a row; it does not come back.

## Slice 1: Report periods
"Báo cáo tháng" becomes "Báo cáo". The rules of [finance.md](finance.md) → Slice 3 hold for every kind: per currency, transfers in no total, exact sums, nothing stored.

| Kiểu | What the owner gives | Period | Last table |
|:---|:---|:---|:---|
| Tuần | "Ngày": any day of it | Monday to Sunday | "12 tuần gần đây" |
| Tháng (default, this month) | "Tháng" | the month | "12 tháng gần đây", as now |
| Nhiều tháng | "Từ tháng", "Đến tháng" | up to 60 months | "Từng tháng": the months of the period |
| Năm | "Năm" | January to December | "Từng tháng": the months up to this one |

- The page shows only the boxes of the chosen kind (a small script; without it all show, and only those of the kind count). First filled in: today, this month, the last 6 months with this one, this year.
- A period is always the whole week, month or year of the calendar, in titles, links and the API; no transaction can lie after today, so nothing is cut off. Refused: a day after today, a month (for several: the last one) after this one, a year after this one. The week and the year of today are fine though they end later.
- Titles: "Báo cáo tuần 21/12/2026 – 27/12/2026", "Báo cáo tháng 12/2026", "Báo cáo từ 07/2026 đến 12/2026", "Báo cáo năm 2026". Links "Kỳ trước" and "Kỳ sau": the week, month or year before and after, for several months as many months; left out where it would be refused.
- The wallet table reads "Đầu kỳ" and "Cuối kỳ" for every kind. The last table is newest first; its rows open the report of that week or month, a row before 01/01/1900 stays text. Empty: "Kỳ này chưa có giao dịch."
- Links to the ledger carry the period: a new filter "khoảng ngày" there reads "21/12/2026 – 27/12/2026" and shows only while used.

| Refused | Text (the page then shows this month) |
|:---|:---|
| Tuần | Chọn một ngày từ 01/01/1900 đến hôm nay. |
| Tháng | Chọn một tháng từ 01/1900 đến tháng này. |
| Nhiều tháng | Chọn từ tháng nào đến tháng nào, từ 01/1900 đến tháng này, tối đa 60 tháng, tháng đầu không sau tháng cuối. |
| Năm | Chọn một năm từ 1900 đến năm nay. |

`GET /api/ledger/report?kind=week|month|months|year` with `date`, `month`, `from` and `to`, or `year`; no `kind`: month. It answers `kind`, `first`, `last` in place of `month`, and `rows` (`{first, last, income, expense, net}`) in place of `months`.
A currency keeps its block when its only wallets are closed at zero but it has entries in the last table. The form has `novalidate` (a box of another kind, hidden or not, must never stop "Xem"): the server refuses, in Vietnamese.

## Slice 2: Budgets
**What it is.** An amount in one currency for one Chi category, from a month on, until another amount takes over. A month's budget is the newest one that starts in that month or before. An empty box means no budget; that too holds from its month on.
What is left at the end of a month is not added to the next one.

- **Spent** = the Chi transactions of that month and currency in the category, its children included, as in the report. Money that comes back as Thu does not lower it; transfers never count.
- A top category and its children may each have one; they are compared on their own, and no rule ties the sums. "Tổng" adds the top categories that have a budget and the children whose top category has none, and what was spent in just those.
- **Which months**: this month and the 12 after it can be changed. Earlier ones are only shown, and a change counts from its own month on, so what an old month had does not move. (It can still change by what the other machine set in time but sent late, by taking a budget back out of a backup, and what was spent follows a category that moves.)
- **"Áp dụng"**: "Từ tháng này trở đi" (default) or "Chỉ tháng này". It counts for the boxes that were changed. A month set alone is skipped by the months after it, which go on with the amount before it; its box reads "chỉ tháng này".
  A box that was not changed is never touched, whatever is chosen: to keep the amount of a month set alone, type it again in the month after it.
  A change "từ tháng này trở đi" does not touch a later month that was set itself: "Tháng 02/2027 đã có ngân sách riêng cho Quà tặng nên giữ nguyên." (each such category, its first such month).
- **Words**: less than 80% "Còn 1 800 000"; from 80% "Sắp hết, còn 300 000"; exactly all "Vừa hết"; more "Vượt 150 000".

**Page "Ngân sách"** (`ledgerentry/budgets/`), title "Ngân sách tháng 12/2026": a month box with "Xem", "Tháng trước", "Tháng sau"; "Tiền tệ" only when an open wallet or a budget has another one than VND; then every Chi category as a tree: Danh mục · Ngân sách (a box) · Đã chi · Còn lại · Tháng trước đã chi.
Below: Tổng, "Áp dụng", "Lưu". Help above: "Đặt một lần, các tháng sau tự dùng lại. Ví dụ: 3000000. Để trống: không đặt ngân sách."
**Report of a month**: "Chi theo danh mục" gains "Ngân sách" and "Còn lại" ("—" without one); as before it lists only categories with spending. **After saving a Chi** in the admin, one line for the category and one for its top category, each only when it is at 80% or more:
"Ăn uống tháng 12/2026: đã chi 2 700 000 trên 3 000 000 VND, còn 300 000." or as in walk-through 5; on 100% "…, vừa hết.". A transaction of another month speaks of its own month.

| Case | Text |
|:---|:---|
| Saved | Đã lưu ngân sách tháng 12/2026. |
| Nothing changed | Ngân sách không có gì thay đổi. |
| Amount | Ngân sách là số dương, ví dụ 3000000, hoặc để trống. Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ. |
| Too large | Số tiền quá lớn. |
| Month | Ngân sách chỉ đặt được cho tháng này và 12 tháng tới. |
| Changed meanwhile | Ngân sách đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra nên chưa lưu gì. Đây là bản mới nhất: xem lại rồi lưu. |
| A Thu category (API) | Chỉ danh mục Chi mới đặt được ngân sách. |
| No Chi category | Chưa có danh mục Chi: thêm ở Tài chính → Danh mục trước. |

**The box "Tài chính" on the admin home page**, each line only when it holds, a link, and never an amount. This slice: "Vượt ngân sách tháng này: Ăn uống, Đi lại." (budgets passed, VND first, tree order, at most 5, then "và 2 danh mục khác").
Slice 3 adds "3 khoản cần xem lại.", Slice 4 the line of a broken Gmail connection. Nothing to say: no box.

An amount that is refused: nothing is saved at all, the text stands at that amount and everything typed stays.

**Model** `Budget` ("ngân sách"), a synced record: `category` (FK, CASCADE), `currency` (FK, PROTECT), `month` (its first day), `amount` and `month_amount` (minor units, null or ≥ 0, not both null), `rev`. Unique by category, currency and month. `amount` is what holds **from** this month on, `month_amount` what holds **in** this month only; 0 is "no budget", null is "nothing set here".
A month has its `month_amount`, else the newest `amount` at or before it. So a month set alone leaves the amount it sits on where it was, and both travel and conflict as one choice: whoever wins February also wins the months that follow from it.
The id is worked out from category, currency and month, so both machines setting the same month is one record: no conflict when they made the same change to the same version, else a conflict to choose in. A row is never deleted, only emptied; deleting a category takes its budgets with it, and its confirmation page is refused when a budget changed meanwhile.
The first `rev` is worked out too, but only on a machine that never wrote and never received that record: after a delete it would be a version the other machine takes for an old one, and the change would be lost without a word. So two machines that both set it again after a delete are asked, even for the same amount. A machine that was ever restored from a backup has forgotten what it wrote and received, so it never works out a first `rev`: the same amount, or the same day skipped, set on both before they sync is then asked too (known limit).
`GET /api/budgets?month=&currency=` · `PUT /api/budgets` `{month, currency, only_this_month, budgets: [{category, amount}]}`: only the categories named change, all or none.

## Slice 3: Repeats
**A repeat** ("khoản lặp lại") says what will come and when. It never enters anything by itself: on the day it waits in "Cần xem lại".

| Field | Rule and help |
|:---|:---|
| Tên | 1–200 characters. "Ví dụ: Tiền nhà. Cũng là ghi chú của giao dịch." |
| Loại, Ví, Danh mục, Đến ví | As for a transaction. A transfer only between two wallets of one currency. |
| Số tiền | "Để trống nếu mỗi lần một khác, ví dụ tiền điện." |
| Lặp lại | Mỗi tuần, Mỗi tháng (default), Mỗi năm |
| Cách mấy kỳ | 1–12, default 1. "1: kỳ nào cũng có. 3 với Mỗi tháng: ba tháng một lần." |
| Ngày đầu tiên | "Các lần sau tính từ ngày này. Ngày 31 thì tháng ngắn dùng ngày cuối tháng. Ngày đã qua cũng được: app chỉ nhắc từ hôm nay." |
| Ngày cuối | "Để trống nếu chưa biết khi nào hết. Ví dụ trả góp: ngày của lần cuối." Not before the first day |

- **The days** are always counted from the first one: 31/01, 28/02, 31/03; 29/02 yearly is 28/02 in other years.
- **Due**: every such day from the day the repeat was added up to today that was neither entered nor skipped. Weeks without opening the app: all of them wait, oldest first. When Lặp lại, Cách mấy kỳ or Ngày đầu tiên change, counting starts again from today; other changes hold for every one not entered yet.
- **Coming**: the page lists the next 7 days under "Sắp tới", to read only.
- **Looks the same**: a visible transaction of the same type and wallets, at most 3 days from the due day, with the same amount (without an amount: the same category), that no other due day has taken; the nearest day first, one per row. When two days name one transaction all the same (each machine took it for another repeat), it settles the older one (on one day: the smaller id) and the other day waits again. Known limit: once that transaction is deleted both count as settled; "Nhắc lại" brings one back.
- Known limit: an old version of a repeat taken back from a backup brings its old schedule with the day counting started then, so the days since wait; "Bỏ qua" settles them.
- "Bỏ qua" always works, whatever is wrong with the wallet or the day, so nothing blocks the list.
- **Deleting** a repeat stops the reminders; its transactions stay. Deleting a transaction does not bring its reminder back; "Nhắc lại" on the repeat's page does, and that day then waits until it is entered or skipped, whatever the schedule says by then.

**Page "Cần xem lại"** (`ledgerentry/review/`): button on the ledger list with the number, "Cần xem lại (3)", and the section "Khoản đến hạn": Ngày · Khoản · Ví · Danh mục · Số tiền (a box, filled in) · "Ghi" · "Sửa rồi ghi" · "Bỏ qua".
"Ghi" enters it on its due day; "Sửa rồi ghi" opens the add form filled in; saved, it settles the row and comes back here. At most 100 rows. A repeat's page lists its last 12 days, with "Xem tất cả" for the older ones: "Đã ghi" (a link to the transaction, or "giao dịch đã xóa"), "Bỏ qua" (each with "Nhắc lại") or "Đang chờ".
The ledger gains the filter "nguồn": "Tự nhập", "Khoản lặp lại". It says how a transaction was entered and never changes: not when it is edited, not when its repeat is deleted, not when a due day is attached to it.

| Case | Text |
|:---|:---|
| Nothing waits | Không có khoản nào cần xem lại. |
| Entered, skipped, taken | Đã ghi “Tiền nhà” ngày 05/01/2027. · Đã bỏ qua lần này. · Đã gắn với giao dịch có sẵn. |
| No amount in the row | the amount text of a transaction |
| Closed wallet | Ví đã đóng: sửa khoản lặp lại để chọn ví khác, hoặc xóa khoản đó. |
| Settled or changed meanwhile | Khoản này đã thay đổi hoặc được xử lý ở nơi khác (đồng bộ hoặc tab khác) nên chưa ghi gì. Đây là danh sách mới nhất. |
| The suggested transaction changed | Giao dịch đó đã thay đổi hoặc bị xóa nên chưa gắn. Xem lại danh sách mới. |
| Other currency | Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ. |
| Tên · Cách mấy kỳ · days | Tên cần có chữ hoặc số, tối đa 200 ký tự. · Cách mấy kỳ là số từ 1 đến 12. · Ngày cuối không được trước ngày đầu tiên. |
| Deleting its category | Danh mục đang dùng cho một khoản lặp lại: đổi danh mục ở khoản đó trước. Không thấy khoản đó thì ví của nó đang trong thùng rác: khôi phục ví trước. |
| More than 100 | Đang hiện 100 khoản cũ nhất trong 140. |

**Models**, both synced records with a `rev`: `Recurring` ("khoản lặp lại": the fields above, `remind_from`; `wallet`, `to_wallet`, `category` PROTECT) and `RecurringTurn` ("lần đến hạn": `recurring` CASCADE, `due_on`, `state` open, recorded or skipped, `entry` SET_NULL; recorded without an entry: it was deleted, the day stays settled). `LedgerEntry` gains `source` (manual, repeat). The id of a turn is worked out from the repeat and the day, so one day is one record on both machines (rows of the API carry a `state`, sent back with every action, so that a row changed meanwhile is refused there too): the same decision on both is no conflict, another one is a conflict to choose in.
The transaction is an ordinary one with an id of its own, because its id says when it was entered and the wallet checks count on that. So "Ghi" pressed on both machines before they sync makes two transactions and a conflict on the turn, which shows both (day, amount, wallet, note); the owner deletes the one too many, and "Có thể trùng" points at it when the amounts are equal. The same holds for entered here and skipped there.
A payment that was entered stays valid whatever happens to its repeat. A wallet that a repeat names is not deleted, neither to the trash nor for good (Claude, 2026-12-29: the owner's rule for a wallet with transactions; letting the repeats go with it lost settled days between two machines): "Ví đang dùng cho khoản lặp lại nên không xóa được. Sửa khoản đó để chọn ví khác, hoặc xóa khoản đó trước." Only two machines at once can still put such a wallet in the trash; its repeats then show nowhere until it is back.
`/api/recurring` (GET, POST), `/api/recurring/{id}` (GET, PATCH, DELETE), `GET /api/ledger/review`, `POST /api/recurring/{id}/turns/{date}` `{action: record|skip|take|reopen, amount, entry}`.

## Slice 4: Bank e-mails
### Connecting (page "Thư ngân hàng", `ledgerentry/mail/`)
Done once, by the owner, on one machine; the other gets the transactions by sync. Connecting both is fine: nothing is entered twice. The page shows the steps:
1. "Bấm “Mở trang Google” và đăng nhập đúng Gmail nhận thư ngân hàng. Ở Application type chọn “Desktop app”, tick ô “I agree…”, để trống ô “AI-powered agent”, bấm Continue. Google báo “access blocked” thì bật xác minh 2 bước cho tài khoản trước, vài phút sau tải lại trang." (`https://console.cloud.google.com/auth/overview/personal`; form and block seen 2026-12-29)
2. "Bấm “Download JSON” để tải file chìa khóa. Google chỉ cho tải một lần." 3. "Bấm “Mở trang Gmail API” rồi bấm Enable." (`https://console.cloud.google.com/apis/library/gmail.googleapis.com`)
4. "Chọn file vừa tải ở đây, bấm “Kết nối với Gmail” và cho phép đọc thư. Google sẽ đưa bạn về lại trang này." Then: "Kết nối xong trên các máy muốn dùng thì xóa file đó trong thư mục Tải xuống được rồi."
5. **"Xem thử"**: what the app understood of the newest 20 e-mails (Ngày · Loại thư · Nơi nhận · Số tiền · Số cuối · Đọc được không). Nothing is saved. Then "Đọc thư từ ngày" (today; at most 12 months back) and "Bắt đầu đọc".

"Quyền Google cấp là đọc cả hộp thư, vì Google không có quyền hẹp hơn. App chỉ hỏi thư của ba địa chỉ: mbebanking@mbbank.com.vn, mbcard@mbbank.com.vn, no-reply@momo.vn." stands above step 4. "Ngắt kết nối" takes the permission and the address off this machine only; the client values stay, so "Kết nối lại" needs no file ("Chọn file khác" takes another one); transactions stay. Under it: "Máy kia vẫn đọc thư. Muốn thôi hẳn trên cả hai máy: gỡ quyền của app ở trang tài khoản Google." with the link (Google takes a permission back for the whole project, so for both machines at once). "Bắt đầu đọc" reads at once. The page names the mailbox it reads; one that is another than the mailbox of the mails already here is refused: "Đây là hộp thư khác với hộp thư đang dùng: đăng nhập đúng Gmail nhận thư ngân hàng."

What the page shows above the two lists, by state (the problem, if any, always first; without the right to change: the texts and no button):
| State | Texts and buttons |
|:---|:---|
| No client file yet, or it no longer counts | steps 1 to 4, "Kết nối với Gmail" |
| Not connected, client kept | "Chưa kết nối với Gmail." · "Kết nối lại" · closed below: "Chọn file khác" with the steps |
| Connected, no day | "Đã kết nối với ten@gmail.com." (without the address while it is not known: "Đã kết nối với Gmail.") · step 5: "Xem thử", "Đọc thư từ ngày", "Bắt đầu đọc" · "Ngắt kết nối" |
| Connected | the same line · "Đọc thư từ 01/10/2026. Lần đọc gần nhất: 29/12/2026 14:05." (or "Chưa đọc lần nào.") · "Đọc thư ngay", "Xem thử" · closed below: "Đổi ngày bắt đầu đọc" · "Ngắt kết nối" |
| The key is refused, or it is another mailbox | as above, and "Kết nối lại" |
| Gmail API not enabled | as above, and "Mở trang Gmail API" under the text |
| Windows does not give the key | only that text |

Messages: "Đã kết nối. Bấm “Xem thử” để kiểm tra, rồi chọn ngày bắt đầu đọc." (a day chosen before: "Đã kết nối lại. App đọc tiếp thư mới."; with a problem left, such as Gmail API not enabled: only "Đã kết nối.") · "Đã ngắt kết nối. Các giao dịch đã ghi vẫn còn." "Xem thử" shows its table on the page it answers with; Đọc được không: "Đọc được", "Không đọc được", "Không chắc do ngân hàng gửi" or "Thư khác"; above it "Đây chỉ là xem thử, app chưa lưu gì."; no mail: "Không thấy thư nào của ba địa chỉ này trong Gmail." "Xem thử" saves no mail, but what it learns of the connection counts: a refused key, a client that is gone, Gmail API not enabled or another mailbox is kept as the problem, so that its button shows; when it works, a problem of the connection goes (an error nobody foresaw stays: that one is about reading). A page opened by an old address of a button, for example after signing in to the app again, leads to "Thư ngân hàng".

### Connecting to Gmail: the rules
- **Connected** means that this machine's key store holds a refresh token; the row in the database never says so. After a restore with the key still here but no day chosen, the page opens at step 5; without the key there is no connection and the home page says nothing, also when Windows does not give the key on a machine that was never connected. Disconnecting leaves no copy of the permission in the key store either, empties the problem and keeps the day and where reading stopped, so connecting again goes on from there.
- **Kept only when it works**: Google's answer has a refresh token and its scope holds `gmail.readonly`, and the mailbox is the right one. Until then the key in use stays as it is, and so does the client. When only the address cannot be asked for (Gmail API not enabled, no answer), the key is kept and the address is compared before "Xem thử" and before the first read.
- **The right mailbox**: the fingerprint of its address is among those of the mails here that are no "Thư khác"; when there is no such mail, any mailbox is right. So a wrong Gmail that only had advertising can be put right, and two machines with two mailboxes both go on.
- **The window**: from the chosen day on, or from a week before the last complete run began when that is later. Choosing a day always starts again from that day (what is here is dropped by its id). A complete run counts only for the mailbox it read, so the right Gmail connected after a wrong one is read from the chosen day. After a clock that was ahead, a complete run in the future is forgotten, and a chosen day in the future counts as none chosen. A run is complete when no mail is left.
- **One bad mail stops nothing**: gone meanwhile: passed over. Too large: it waits as one that cannot be read. An error on one: passed over and tried again by the next run; the run is not complete and counts as failed. Two errors in a row, or no network, end the run.
- **Disconnected during a run**: it ends before the next ten mails.

### Reading
- After every automatic sync (at the start, then every 15 minutes) and with "Đọc thư ngay". Only the three senders, from the chosen day on, trash and spam included, since the owner may have deleted one before it was read. What was read is known by its record, not by a time: a run lists every page of ids since the chosen day (Vietnam time; after a complete run, since a week before it), drops those already here, and reads the rest oldest first, at most 200; the next run goes on. One run at a time, and "Xem thử" starts none. A failed sync does not stop the reading.
- **Fixed rules, one reader per kind of mail** (Strategy in a registry). Taken: the day (Vietnam time), the amount, who gets it, the content, the reference, the last 4 digits of the account or card. The text of the mail itself is never kept.
  | Mail: sender, subject | Day | Amount | Nơi nhận | Paid from |
  |:---|:---|:---|:---|:---|
  | MB transfer: mbebanking@, "Thong bao giao dich thanh cong" | Ngày, giờ giao dịch `DD-MM-YYYY hh:mm:ss` | Số tiền giao dịch `(VND) 9,999,999.00` | Người thụ hưởng `NAME - account`, sometimes with ` (bank)`; Nội dung chuyển tiền is the content, Số tham chiếu the reference | Tài khoản trích nợ `BANK - 9999999999 (VND)` |
  | MB card: mbcard@, "Thông báo thông tin giao dịch thẻ" | the same label, `YYYY-MM-DD hh:mm:ss` | Giao dịch gần nhất `-999,999 VND`, `-12.34 USD`: only below zero | Nội dung (the shop); no reference, no status | Thông tin thẻ `999999....9999` |
  | MoMo: no-reply@, "Giao dịch thành công" | Thời gian `YYYY-MM-DD hh:mm:ss` | Tổng cộng `999.999`, always VND: after discounts, with the fee | Dịch vụ; Mã giao dịch is the reference | Nguồn tiền: "Ví MoMo" gives `momo` |
- The page of a mail is read as its pieces of text in order (one per cell, `div` or line): a label must stand there exactly once, as a whole piece, and the piece after it is its value; an empty cell is an empty piece, so a missing value is never replaced by the text after it. A value broken by a line break inside its cell is not read (only the content may have one): `65<br>.000` must not become 65; nor is one that goes on in the next piece (`.000`). So two cells and two `div`s read the same.
- **Nguồn tiền** other than "Ví MoMo" (Claude, 2026-12-29): the money left another account, and MB may announce the same payment. It always waits, with its source shown.
- **A MoMo transfer to a person** (assumption, no sample yet: "Dịch vụ" then says "Chuyển tiền…" and not to whom): a Dịch vụ with the words "chuyển tiền" always waits and cannot teach the app, so it has no "Lần sau tự ghi".
- **A bill paid in the MB app** (seen in the owner's own mails, 2026-12-29) comes with the sender and subject of a transfer: "Loại giao dịch" is "Thanh toán hóa đơn", there is no "Người thụ hưởng", and "Mã khách hàng" (one word with a digit) stands in its place; the rest is as in a transfer.
  Nơi nhận is "Thanh toán hóa đơn" and is compared together with the code, so the electricity bill and the water bill are learnt apart. Its content is "Mã khách hàng …", followed by the mail's own content only when that says more than "THANH TOAN HOA DON": the note reads "Thanh toán hóa đơn · Mã khách hàng 0000111122".
  A mail without a payee that is no bill, or a bill without its code, counts as not read. Known limits: a code with a dash or a dot is not read (none seen yet); the mail names no provider, so two bills with one code are learnt as one.
- For a transfer the whole of "Người thụ hưởng" is compared, account included, since two people can have one name; the row and the note show only the name.
- Every field in exactly the expected form, or the mail counts as not read: nothing is guessed, its fields stay empty and the reason is kept with it, so the other machine can explain it too. So does a "Tình trạng" that is not success, in any of the three kinds, and a transfer whose account is in another currency than its amount.
- **Is it really from the bank?** Exactly one From address, one of the three; and in the topmost `Authentication-Results`, which must be by `mx.google.com`, exactly one DMARC result, "pass", for that address's domain. Both headers are read as they came, before any decoding, since a decoded one can be made to say anything. Anything else (none, two, another domain, a form that cannot be read, a mail built to hold the reader up: over 5 MB, one of the headers it reads over 8 KB, more than 200 parts) waits for the owner, and what is entered from such a mail never teaches the app anything, and its number is not asked about. The check trusts what Gmail writes about a mail it received; it proves the sender's domain, not that a payment is new.
- **Two notices of one payment** wait: "Có thể khoản này đã được báo ở thư ngày 25/12/2026. Trùng thì bấm “Bỏ qua”." That is a mail of the same kind with the same reference; or, for the card mails, which have none, with the same card, time to the second, amount and Nơi nhận; or an MB mail of the same day, amount and wallet as a MoMo payment "paid from elsewhere" that is entered already. The later one says so, or the one whose payment is entered: skipping the duplicate never marks the first notice. Nothing is entered by itself when another notice of the payment was settled in any way (skipped, or entered and deleted): that mail waits, without a reason.
- Another subject from these senders (advertising, notices) is no transaction: it stands under "Thư khác" on the page with its day and subject, the newest 50, so that a changed subject line does not go unseen.

### What is entered at once
A mail whose amount is in the wallet's currency, whose last digits belong to one open wallet, and whose Nơi nhận was entered before with "Lần sau tự ghi". It takes Loại, category or receiving wallet of the newest transaction from that Nơi nhận **as it is now**: the owner corrects
one transaction and the next follows. The newest settled mail from it decides alone (by its time, then its id; any open conflict about it counts, also one that only the PIN shows): skipped, its transaction deleted, turned into a Thu, without the tick, or in a conflict that waits for the owner, the app asks again and does not look at older ones. A mail teaches only when Google's check passed and it was read. Everything is checked as for a transaction typed by hand (open wallets, not the same one twice, dates). Note: "Nơi nhận · nội dung", at most 200 characters.
Names are compared whole (upper and lower case and spaces do not matter; accents and signs do, "C++" is not "C"), within one kind of mail.

**Everything else waits** in "Cần xem lại" and is **not a transaction yet**: no balance, report or budget counts it. The wallet list and the wallet's checks say so: "3 thư của ví này đang chờ xem lại."

### Section "Từ thư ngân hàng" of "Cần xem lại"
- On top, one question per unknown number: "Số cuối 4321 (thẻ MB) là ví nào?" with a list and "Lưu". The answer is kept in the new wallet field "số cuối trong thư" ("Ví dụ: 6789, 4321. Ví MoMo ghi momo. App tự điền khi bạn chọn ví ở trang Cần xem lại. Hai thẻ trùng số cuối: ghi ở cả hai ví, app sẽ hỏi từng lần."), where it can be changed. Refused:
  "Ghi 4 số cuối, cách nhau bằng dấu phẩy, ví dụ: 6789, 4321; ví MoMo ghi momo."
- Rows, oldest first, at most 100: a tick "Ghi" · Ngày · Nơi nhận và nội dung · Ví · Số tiền · "Ghi là" (the Chi categories, then "Chuyển đến: MoMo" for each open wallet of that currency) · "Lần sau tự ghi" · "Sửa rồi ghi" · "Bỏ qua" · "Mở thư" (the mail in Gmail, a new tab). One button "Ghi các dòng đã chọn" for the rows
  ticked "Ghi", and only those. Choosing in "Ghi là" sets the tick (a small script); what the app filled in never does. A row that is refused stays, with its reason; the others go through: "Đã ghi 5 khoản." and, when some stay, " 1 dòng chưa ghi được: xem lý do ở dòng đó." "Bỏ qua": "Đã bỏ qua thư này."
  A row settled on the other machine or in another tab meanwhile gives the text of Slice 3.
- **Nothing typed is lost** (2026-12-29): "Ghi các dòng đã chọn", "Bỏ qua" and "Lưu" all send the whole section, and the page comes back with what was typed and ticked in the rows that stay. Only a row that changed meanwhile comes back without its tick and with its own wallet and amount, since the figure typed was for something else; its "Ghi là" stays. Enter in a box does the same as "Ghi các dòng đã chọn". What the app itself filled in is not "typed": in a row without a tick it follows the newest choice and estimate. Leaving the page another way with rows ticked or changed ("Sửa rồi ghi", a button of "Khoản đến hạn") makes the browser ask first; closing NSFW, by hand or by itself, never waits for that question.
- "Sửa rồi ghi" shows what the mail says ("Thư ghi 12 USD.") under Số tiền. The mail's own figure is refused for a wallet of another currency: "Thư ghi 12 USD, còn ví này dùng VND: nhập số tiền ví đã trừ." So is any figure the app filled in for a wallet of another currency, an estimate, the amount of a repeat or the difference of a wallet check: "App điền 315 000 VND, còn ví này dùng USD: nhập số tiền của ví này."
- "Lần sau tự ghi" starts ticked for card and MoMo mails (a shop) and empty for transfers (a person). A Nơi nhận known without the tick has its last choice filled in, and the tick stays empty until the owner sets it.
- **Foreign amounts** (a currency that is not the wallet's) always wait: the foreign figure is shown, and Số tiền is a box filled in with foreign amount × (paid ÷ foreign) of the last payment entered for that shop in the same two currencies, rounded to the wallet's smallest unit, else empty. No rate is fetched.

| Why it waits | Text in the row |
|:---|:---|
| New Nơi nhận, or no tick | (none) |
| Foreign amount, filled in · empty | Ước tính từ lần trước: sửa theo số ngân hàng đã trừ. · Nhập số tiền ngân hàng đã trừ. |
| Announced before | the text of "Two notices" |
| MoMo paid from elsewhere | Trả bằng “MB Bank”, không phải Ví MoMo: chọn ví. MB cũng báo khoản này thì chỉ ghi một thư. (with a list of the open wallets) |
| Number unknown · on two wallets | Chọn ví cho số cuối 4321 ở trên trước. · Hai ví cùng số cuối này: chọn ví. (the row then has a list of those wallets; a closed one counts as one of the two, but is not in the list) |
| A wallet of another currency was chosen in such a list | Ví này dùng USD, còn thư ghi VND: bấm “Sửa rồi ghi” để nhập số tiền ví đã trừ. |
| Closed wallet (no open one has the number) | `WalletClosed` |
| Before the wallet's start | Trước ngày bắt đầu của ví: số dư đầu có thể đã tính khoản này. Đúng vậy thì bấm “Bỏ qua”. |
| Google's check failed | Không chắc thư này do ngân hàng gửi. Mở thư kiểm tra trước khi ghi. |
| Not read | App không đọc được thư này. Bấm “Mở thư”, rồi “Sửa rồi ghi” để tự điền, hoặc “Bỏ qua”. |

One reason is shown, the first that holds: check failed, not read, same reference, MoMo paid from elsewhere, number or wallet, before the start, foreign. A mail that was not read shows the day it was sent, and "Sửa rồi ghi" starts with that day.

### A transaction that came from a mail
- Its page shows "Nguồn: thư MB ngày 25/12/2026" and the box "Lần sau tự ghi"; the ledger gets the filter "nguồn" (Thư ngân hàng, Khoản lặp lại, Tự nhập). It can be changed like any other.
- Deleted, it does not come back: its mail then counts as "Bỏ qua". "Thư ngân hàng" lists every mail without a transaction, newest first, 100 on a page, with "Đưa lại" (no limit of days: the first read may go 12 months back).
- Typed by hand as well: "Có thể trùng" shows both, as for anything entered twice.

### Two machines, one mail
`BankMail` ("thư ngân hàng"), a synced record: `kind` (the three, or "không rõ" when the sender cannot be told), `message_id` (Gmail's, unique), `mailbox` (a fingerprint of the address, so that a machine that only got mails by sync knows the right one), `sent_at`, what was read (above, each may be empty), `subject` (only of "Thư khác"), `problem` (none, not read, check failed), `state` (waiting, settled, other), `round`, `rev`. It does not say what was decided: **a mail with a transaction is entered, whatever its state; a settled one without is skipped.** So nothing can contradict the ledger, whatever is deleted or brought back, here or there.
`LedgerEntry` gains `mail` (SET_NULL, at most one transaction each: a second one that comes by sync is held as a conflict, as for a name used twice) and `remember` ("Lần sau tự ghi"); `source` gains "Thư ngân hàng". Amount, wallet, type, category and `remember` are one choice in a conflict.
- The mail's id is worked out from the message id alone, its first `rev` from what was read; settling it has a `rev` worked out from the one before and `round`, the same for entered and skipped. In a conflict a mail is one choice as a whole.
- A machine once restored from a backup works these out too, unlike for budgets and repeats: else every mail read on both machines would be asked about from then on. It is safe here because a mail is never deleted and a transaction brought back gets another id: an old version sent again is an old one there, and the newer one comes back.
- The transaction's id is worked out from the message id and `round`, with the time of the payment in it (the wallet checks read it as the moment of entry, and that is when the money left; the time of the mail when it is earlier or nothing was read); its `rev` from all it holds. "Đưa lại" adds one to `round`, so what was deleted never comes back under its old id; it is refused while the transaction is there. Taking an old version of a mail back from a backup never lowers `round` nor makes a settled mail wait again: "Muốn ghi lại khoản này thì bấm “Đưa lại” ở trang “Thư ngân hàng”."
So by the rules of [sync.md](sync.md) (Each record's history):
- both machines read and enter it the same way: one transaction, no conflict;
- entered in two different ways, the tick included: one transaction, one conflict with everything in it;
- entered here, skipped there: the transaction stays, since it is the one that says something; the owner deletes it if it was wrong;
- one payment announced by two mails, each read by another machine: both are entered, and "Có thể trùng" shows them after the sync;
- two versions of the app read it differently: a conflict on the mail, and one on the transaction when both entered it; until the owner chose, that mail teaches nothing.

Known limits (three or more unusual events each, seen by the owner, nothing lost): entered here while the other machine skipped the mail and brought it back: after deleting the transaction the mail is asked about once more; and entered there too, the two transactions are a clash that ends when the owner deletes one. A transaction entered and deleted before the first sync, then a restore without the last bundles: it can come back.

### When something is wrong

| Case | Text (on the page; the first four also in the box on the home page) |
|:---|:---|
| Google no longer accepts the key (password changed, six months unused, permission taken back) | Gmail cần kết nối lại nên chưa đọc được thư mới. (button "Kết nối lại": no new file needed) |
| The key file no longer counts (client deleted, or its secret changed) | File chìa khóa này không còn dùng được: làm lại từ bước 1. |
| Connected, no day chosen (after a restore) | Gmail đã kết nối nhưng chưa chọn ngày bắt đầu đọc thư. (on the page a plain line, not a red box: it is the next step, not an error) |
| Every run has failed for 3 days (counted from the first failed one; a machine that was off after a good run shows nothing) | App chưa đọc được thư từ 22/12/2026. (the last good run, or the day of connecting; then the last reason) |
| No network, or Google answers with an error | Không kết nối được với Gmail. App tự thử lại sau 15 phút. |
| No network, no answer or an unforeseen error while signing in; no network or no answer in "Xem thử" or while no day is chosen (the app does not try again by itself) | Không kết nối được với Gmail. Thử lại sau vài phút. |
| An error nobody foresaw in "Xem thử" | App gặp lỗi khi đọc thư. Thử lại sau vài phút. |
| An error nobody foresaw | App gặp lỗi khi đọc thư. App tự thử lại sau 15 phút. |
| Gmail API not enabled | Chưa bật Gmail API: bấm “Mở trang Gmail API”, bấm Enable, đợi vài phút rồi bấm “Xem thử”. |
| Wrong file | File này không phải file chìa khóa “Desktop app” tải từ Google. |
| Permission refused, or the attempt is older than 10 minutes | Chưa kết nối: bạn chưa cho phép hoặc trang đã hết hạn. Bấm “Kết nối với Gmail” lần nữa. (a client kept: Bấm “Kết nối lại” lần nữa.) |
| Google's way back opened a second time while connected | Gmail vẫn đang kết nối, không cần làm lại. |
| Windows does not give the key now (once it does again, the text goes) | Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại. |
| Not connected | Chưa kết nối với Gmail. |
| Another run is going | Đang đọc thư, đợi một chút. |
| A day in the future or more than 12 months back | Chọn một ngày trong 12 tháng gần đây, không sau hôm nay. |
| Read | Đã đọc thư: tự ghi 4 khoản, 2 khoản chờ xem lại. · Không có thư mới. · (mails left) Còn thư chưa đọc, app đọc tiếp sau 15 phút. |

API: `/api/wallets` gains `mail_tails`; `GET /api/bank-mail` (state and list), `POST /api/bank-mail/{id}` `{action: record|skip|reopen, …}`, `POST /api/bank-mail/read`. Connecting is only in the admin.

### How it talks to Google
Standard library only (`urllib`, `email`, `html.parser`), behind an adapter with a fake for tests; Google's client library would bring several packages for four requests. OAuth for desktop apps with PKCE (S256) and a `state` that belongs to the session, works once and ends after 10 minutes; the attempt lives in memory only. It starts and comes back on `127.0.0.1`, never `localhost`, and comes back to the root of the app (`http://127.0.0.1:<port>/`, the form Google's pages show; whether a path is allowed is not said there). The root without `state` leads to the admin. The page it comes back to always leads on to a clean address, whatever happened, and never through the login page (which would carry the code along in its address); without a login nothing is exchanged and the owner starts again. Nothing of it is logged, by the development server either. Scope `gmail.readonly`; Google's addresses are fixed in the code.
The client file's two values and the refresh token live in Windows Credential Manager of that machine: never in the database, a log, a URL of ours, a backup or a bundle. Kept only on this machine, not synced: from which day to read, the last runs and their problem.

**Checked in Google's pages (2026-12-28)**: a Personal-mode project serves only the account that made it, needs no verification, shows no warning and is free of the 7-day limit; the kind cannot be changed later; a refresh token ends when the password changes (Gmail scopes) or after six months unused.
**Not said there, seen since**: Personal mode gives `gmail.readonly` (the owner connected on 2026-12-29). Should Google ever change that, nothing in the code changes: a **new** project of the kind "External" set "In production", where Google shows a warning once (a Personal one cannot be changed). The layout of the three mails is taken from real ones, with made-up values in the tests.

## Where it all goes
- **Sync**: `finance.budget`, `finance.recurring`, `finance.recurringturn`, `finance.bankmail` ("Ngân sách", "Khoản lặp lại", "Lần đến hạn", "Thư ngân hàng") travel as transactions do; the bundle format stays, the other machine updates the app first. In a conflict amount, wallet, type and category are one choice, as they are for a transaction.
- **Migrations** only add tables, the wallet's column, and on a transaction "nguồn" (Slice 3), `mail` and `remember` (Slice 4), empty for what is there. No new dependency. **Export**: `wallets.md` and `ledger.md` as today; the new records join the full export (step 8 of the list).
- **Privacy**: finance is never NSFW, so everything answers the same with and without the PIN. Addresses hold ids, dates and fixed words only; logs ids and counts. Google learns only that the app asks for the mails of three senders. The canary gains each new record, page and endpoint.
- Every write goes through a service with the outbox; one that changes nothing writes nothing.

## Tests (written first)
Reports: week bounds over a year's end, 60 and 61 months, this period up to today, the row tables, wallet start and end against the balance, links with the period. Budgets: the amount that holds for a month (property test against a list by hand), only this month, past and far months, spent with children, 79, 80, 100
and 101%, all or none, both machines. Repeats: days that do not exist, every 2 weeks and 3 months, long absence, a changed schedule, the look-alike and its near misses, each action twice, both machines. Mails: each kind from made-up mails, every wrong form is "not read", forged, doubled and unchecked senders, a wrong or used `state`, a logout meanwhile, another mailbox, on a machine that never connected too, one reference twice, one row ticked beside two filled in, two cards with one number, a Chi turned into a Thu, skipped and brought back here while entered there, foreign amounts, what is remembered and forgotten, deleted and brought back,
trash and spam, 201 mails, a run cut off in the middle, a mail of 00:30 on the first day, a lost permission, no key or token in logs, pages, database and bundles; two machines in every order of reading, entering and syncing. The walk-throughs, every text, canary, migrations both ways.

## Looked at (2026-12-28)
- **Actual** lists what is expected and links a real transaction to it when the day is within 2 days and the amount about the same; its schedules can also enter by themselves. Taken: expected and real are two things that get linked. Not taken: linking or entering without a press (owner: repeats only remind).
- **Firefly III** creates the transactions of a repeat by itself (search summary, its pages could not be opened): rejected for the same reason.
- Rejected: a budget row for every month (typing the same numbers twelve times); entering waiting mails with a category "Chưa rõ" (reports and budgets would be wrong without anyone noticing); keeping mails apart on each machine (skipping one here would leave it waiting there); a rule editor for categories (one more thing to learn; the last choice is the rule).

## Not included
One budget for the whole month, what is left carried over, Windows notifications, forecasts, repeats across currencies, money coming in (no such mail was found; "Đối chiếu" shows what is missing), other banks, gold and crypto, charts (Phase 9).

Decisions (owner, 2026-12-27): reports for a week, several months and a year; a budget per category per month; repeats remind and the owner confirms; transactions from bank e-mails, MBBank first, entered at once, those without a category in "Cần xem lại"; a foreign payment waits with an amount worked out from the last one; Gmail API, read-only, Personal mode, three senders, fixed rules, never an AI; a MoMo top-up is a transfer.
Decisions (owner, 2026-12-28): the spec as written; a mail that waits counts in no balance; card and MoMo shops are remembered, a transfer to a person is asked each time unless ticked; what is left of a budget is not carried over; reminders only inside the app;
when Slice 4 is reached, Claude may look at three real mails for their layout (no value copied), and the owner signs in and tries "Xem thử".
