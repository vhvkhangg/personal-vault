# Report periods, budgets, repeats and bank e-mails

The second part of `finance`, built on wallets, categories, transactions, the monthly report, possible duplicates and wallet checks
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
- The current week, month or year counts up to today. A period that starts after today is refused.
- Titles: "Báo cáo tuần 21/12/2026 – 27/12/2026", "Báo cáo tháng 12/2026", "Báo cáo từ 07/2026 đến 12/2026", "Báo cáo năm 2026". Links "Kỳ trước" and "Kỳ sau": the period of the same length before and after; left out where it would be refused.
- The wallet table reads "Đầu kỳ" and "Cuối kỳ" for every kind. The last table is newest first; its rows open the report of that week or month, a row before 01/01/1900 stays text. Empty: "Kỳ này chưa có giao dịch."
- Links to the ledger carry the period: a new filter "khoảng ngày" there reads "21/12/2026 – 27/12/2026" and shows only while used.

| Refused | Text (the page then shows this month) |
|:---|:---|
| Tuần | Chọn một ngày từ 01/01/1900 đến hôm nay. |
| Tháng | Chọn một tháng từ 01/1900 đến tháng này. |
| Nhiều tháng | Chọn từ tháng nào đến tháng nào, từ 01/1900 đến tháng này, tối đa 60 tháng, tháng đầu không sau tháng cuối. |
| Năm | Chọn một năm từ 1900 đến năm nay. |

`GET /api/ledger/report?kind=week|month|months|year` with `date`, `month`, `from` and `to`, or `year`; no `kind`: month. It answers `kind`, `first`, `last` in place of `month`, and `rows` (`{first, last, income, expense, net}`) in place of `months`.
With this slice go the notes left in `finance.md` → Slice 3 → Deferred that touch the same lines, a currency that loses its block when its only wallets are closed at zero included.

## Slice 2: Budgets
**What it is.** An amount in one currency for one Chi category, from a month on, until another amount takes over. A month's budget is the newest one that starts in that month or before. An empty box means no budget; that too holds from its month on.
What is left at the end of a month is not added to the next one.

- **Spent** = the Chi transactions of that month and currency in the category, its children included, as in the report. Money that comes back as Thu does not lower it; transfers never count.
- A top category and its children may each have one; they are compared on their own, and no rule ties the sums. "Tổng" adds the top categories that have a budget and the children whose top category has none, and what was spent in just those.
- **Which months**: this month and the 12 after it can be changed. Earlier ones are only shown, so an old month never changes.
- **"Áp dụng"**: "Từ tháng này trở đi" (default) or "Chỉ tháng này". It counts for the boxes that were changed. A month set alone is skipped by the months after it, which go on with the amount before it; its box reads "chỉ tháng này".
  A change "từ tháng này trở đi" does not touch a later month that was set itself: "Tháng 02/2027 đã có ngân sách riêng cho Quà tặng nên giữ nguyên." (each such category, its first such month).
- **Words**: less than 80% "Còn 1 800 000"; from 80% "Sắp hết, còn 300 000"; exactly all "Vừa hết"; more "Vượt 150 000".

**Page "Ngân sách"** (`ledgerentry/budgets/`), title "Ngân sách tháng 12/2026": a month box with "Xem", "Tháng trước", "Tháng sau"; "Tiền tệ" only when an open wallet has another one than VND; then every Chi category as a tree: Danh mục · Ngân sách (a box) · Đã chi · Còn lại · Tháng trước đã chi.
Below: Tổng, "Áp dụng", "Lưu". Help above: "Đặt một lần, các tháng sau tự dùng lại. Ví dụ: 3000000. Để trống: không đặt ngân sách."
**Report of a month**: "Chi theo danh mục" gains "Ngân sách" and "Còn lại" ("—" without one). **After saving a Chi** in the admin, one line for the category and one for its top category, each only when it is at 80% or more:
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

**Model** `Budget` ("ngân sách"), a synced record: `category` (FK, CASCADE), `currency` (FK, PROTECT), `month` (its first day), `amount` (minor units, > 0, or null = none), `only_this_month`, `rev`. Unique by category, currency and month: when a month that starts an amount is then set alone, that amount moves to the next month without a row that is set alone, unless one starts there. Its id is worked out from those three, so both machines
setting the same month is one record: one version when the amounts are equal, else a conflict to choose in. A row is never deleted, only emptied; deleting a category takes its budgets with it.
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
- **Looks the same**: a visible transaction of the same type and wallets, at most 3 days from the due day, with the same amount (without an amount: the same category), that no other due day has taken; the nearest day first, one per row.
- **Deleting** a repeat stops the reminders; its transactions stay. Deleting a transaction does not bring its reminder back; "Nhắc lại" on the repeat's page does, and that day then waits until it is entered or skipped, whatever the schedule says by then.

**Page "Cần xem lại"** (`ledgerentry/review/`): button on the ledger list with the number, "Cần xem lại (3)", and the section "Khoản đến hạn": Ngày · Khoản · Ví · Danh mục · Số tiền (a box, filled in) · "Ghi" · "Sửa rồi ghi" · "Bỏ qua".
"Ghi" enters it on its due day; "Sửa rồi ghi" opens the add form filled in; saved, it settles the row and comes back here. At most 100 rows. A repeat's page lists its last 12 days: "Đã ghi" (a link to the transaction), "Bỏ qua" (each with "Nhắc lại") or "Đang chờ".

| Case | Text |
|:---|:---|
| Nothing waits | Không có khoản nào cần xem lại. |
| Entered, skipped, taken | Đã ghi “Tiền nhà” ngày 05/01/2027. · Đã bỏ qua lần này. · Đã gắn với giao dịch có sẵn. |
| No amount in the row | the amount text of a transaction |
| Closed wallet | Ví đã đóng: sửa khoản lặp lại để chọn ví khác, hoặc xóa khoản đó. |
| Settled meanwhile | Khoản này đã được xử lý ở nơi khác (đồng bộ hoặc tab khác) nên chưa ghi gì. |
| The suggested transaction changed | Giao dịch đó đã thay đổi hoặc bị xóa nên chưa gắn. Xem lại danh sách mới. |
| Other currency | Khoản lặp lại chỉ chuyển được giữa hai ví cùng tiền tệ. |
| Tên · Cách mấy kỳ · days | Tên cần có chữ hoặc số, tối đa 200 ký tự. · Cách mấy kỳ là số từ 1 đến 12. · Ngày cuối không được trước ngày đầu tiên. |
| Deleting its category | Danh mục đang dùng cho một khoản lặp lại: đổi danh mục ở khoản đó trước. |
| More than 100 | Đang hiện 100 khoản cũ nhất trong 140. |

**Models**, both synced records with a `rev`: `Recurring` ("khoản lặp lại": the fields above, `remind_from`; `wallet`, `to_wallet` CASCADE, `category` PROTECT) and `RecurringTurn` ("lần đến hạn": `recurring` CASCADE, `due_on`, `state` open, recorded or skipped, `entry` SET_NULL). A turn is written as
a mail is (Slice 4, Two machines): first as open, with an id and `rev` worked out from the repeat and the day, then what was decided; the id of its transaction comes from the open version. So "Ghi" pressed on both machines before they sync is one transaction, or one conflict when the amounts differ. A repeat with a wallet in the trash shows nowhere. A wallet named only by repeats can be deleted, and they go with it.
`/api/recurring` (GET, POST), `/api/recurring/{id}` (GET, PATCH, DELETE), `GET /api/ledger/review`, `POST /api/recurring/{id}/turns/{date}` `{action: record|skip|take|reopen, amount, entry}`.

## Slice 4: Bank e-mails
### Connecting (page "Thư ngân hàng", `ledgerentry/mail/`)
Done once, by the owner, on one machine; the other gets the transactions by sync. Connecting both is fine: nothing is entered twice. The page shows the steps:
1. "Bấm “Mở trang Google” và đăng nhập đúng Gmail nhận thư ngân hàng. Ở Application type chọn “Desktop app”, tick ô điều khoản, bấm Continue." (`https://console.cloud.google.com/auth/overview/personal`)
2. "Bấm “Download JSON” để tải file chìa khóa. Google chỉ cho tải một lần." 3. "Bấm “Mở trang Gmail API” rồi bấm Enable." (`https://console.cloud.google.com/apis/library/gmail.googleapis.com`)
4. "Chọn file vừa tải ở đây, bấm “Kết nối với Gmail” và cho phép đọc thư. Google sẽ đưa bạn về lại trang này." Then: "Kết nối xong thì xóa file đó trong thư mục Tải xuống được rồi."
5. **"Xem thử"**: what the app understood of the newest 20 e-mails (Ngày · Loại thư · Nơi nhận · Số tiền · Số cuối · Đọc được không). Nothing is saved. Then "Đọc thư từ ngày" (today; at most 12 months back) and "Bắt đầu đọc".

"Quyền Google cấp là đọc cả hộp thư, vì Google không có quyền hẹp hơn. App chỉ hỏi thư của ba địa chỉ: mbebanking@mbbank.com.vn, mbcard@mbbank.com.vn, no-reply@momo.vn." stands above step 4. "Ngắt kết nối" takes the permission back at Google and removes the key from this machine; transactions stay.

### Reading
- After every automatic sync (at the start, then every 15 minutes) and with "Đọc thư ngay". Only the three senders, from the chosen day on, trash and spam included, since the owner may have deleted one before it was read. At most 200 e-mails a run, oldest first; the rest in the next.
- **Fixed rules, one reader per kind of mail** (Strategy in a registry). Taken: the day (Vietnam time), the amount, who gets it, the content, the reference, the last 4 digits of the account or card. The text of the mail itself is never kept.
  | Mail | Amount | Nơi nhận |
  |:---|:---|:---|
  | MB transfer | Số tiền giao dịch | Người thụ hưởng; the content goes into the note |
  | MB card | Giao dịch gần nhất, only below zero | Nội dung (the shop) |
  | MoMo | the total: after discounts, with the fee | the service |
- Every field in exactly the expected form, or the mail counts as not read: nothing is guessed. So does a "Tình trạng" that is not success.
- **Is it really from the bank?** The sender's address must match and Google's own check of the mail (`Authentication-Results`, written by `mx.google.com`) must have passed for that domain; a mail without it is never entered by itself.
- Another subject from these senders (advertising, notices) is no transaction: it stands under "Thư khác" on the page with its day and subject, the newest 50, so that a changed subject line does not go unseen.

### What is entered at once
A mail whose amount is in the wallet's currency, whose last digits belong to one open wallet, and whose Nơi nhận was entered before with "Lần sau tự ghi". It takes Loại, category or receiving wallet of the newest such transaction **as it is now**: the owner corrects
one transaction and the next follows. Unticking the box on that newest one makes the app ask again. Note: "Nơi nhận · nội dung", at most 200 characters.
Names are compared as everywhere (upper and lower case, accents and punctuation do not matter), within one kind of mail.

**Everything else waits** in "Cần xem lại" and is **not a transaction yet**: no balance, report or budget counts it. The wallet list and the wallet's checks say so: "3 thư của ví này đang chờ xem lại."

### Section "Từ thư ngân hàng" of "Cần xem lại"
- On top, one question per unknown number: "Số cuối 4321 (thẻ MB) là ví nào?" with a list and "Lưu". The answer is kept in the new wallet field "số cuối trong thư" ("Ví dụ: 6789, 4321. Ví MoMo ghi momo. App tự điền khi bạn chọn ví ở trang Cần xem lại."), where it can be changed. Refused:
  "Ghi 4 số cuối, cách nhau bằng dấu phẩy, ví dụ: 6789, 4321; ví MoMo ghi momo." and "Số cuối này đang ghi ở ví khác: bỏ ở ví đó trước."
- Rows, oldest first, at most 100: Ngày · Nơi nhận và nội dung · Ví · Số tiền · "Ghi là" (the Chi categories, then "Chuyển đến: MoMo" for each open wallet of that currency) · "Lần sau tự ghi" · "Sửa rồi ghi" · "Bỏ qua" · "Mở thư" (the mail in Gmail, a new tab). One button "Ghi các dòng đã chọn" for all rows
  with a choice. A row that is refused stays, with its reason; the others go through: "Đã ghi 5 khoản." and, when some stay, " 1 dòng chưa ghi được: xem lý do ở dòng đó." "Bỏ qua": "Đã bỏ qua thư này."
  A row settled on the other machine or in another tab meanwhile gives the text of Slice 3.
- "Lần sau tự ghi" starts ticked for card and MoMo mails (a shop) and empty for transfers (a person). A Nơi nhận known without the tick has its last choice filled in.
- **Foreign amounts** always wait: the foreign figure is shown, and Số tiền is a box filled in with foreign amount × (VND ÷ foreign) of the last payment entered for that shop in that currency, rounded to whole VND, else empty. No rate is fetched.

| Why it waits | Text in the row |
|:---|:---|
| New Nơi nhận, or no tick | (none) |
| Foreign amount, filled in · empty | Ước tính từ lần trước: sửa theo số ngân hàng đã trừ. · Nhập số tiền ngân hàng đã trừ. |
| Number unknown · on two wallets | Chọn ví cho số cuối 4321 ở trên trước. · Hai ví cùng ghi số cuối này: sửa ở một ví. |
| Closed wallet | `WalletClosed` |
| Before the wallet's start | Trước ngày bắt đầu của ví: số dư đầu có thể đã tính khoản này. Đúng vậy thì bấm “Bỏ qua”. |
| Google's check failed | Không chắc thư này do ngân hàng gửi. Mở thư kiểm tra trước khi ghi. |
| Not read | App không đọc được thư này. Bấm “Mở thư”, rồi “Sửa rồi ghi” để tự điền, hoặc “Bỏ qua”. |

### A transaction that came from a mail
- Its page shows "Nguồn: thư MB ngày 25/12/2026" and the box "Lần sau tự ghi"; the ledger gets the filter "nguồn" (Thư ngân hàng, Khoản lặp lại, Tự nhập). It can be changed like any other.
- Deleted, it does not come back: its mail becomes "Bỏ qua". "Thư ngân hàng" lists what was skipped in the last 90 days with "Đưa lại".
- Typed by hand as well: "Có thể trùng" shows both, as for anything entered twice.

### Two machines, one mail
`BankMail` ("thư ngân hàng"), a synced record: `kind`, `message_id` (Gmail's, unique), `sent_at`, what was read (above), `state` (waiting, entered, skipped, other), `remember`, `entry` (SET_NULL), `rev`. Its id and first `rev` are worked out from the message id and from what was read; what is decided is always a **second** change on top.
So by the rules of [sync.md](sync.md) (Each record's history):
- both read it, one enters it: the other follows; both enter it the same way, by hand or by itself: one transaction, no conflict (its id comes from the waiting version of the mail, its `rev` from what it holds; brought back after a delete, the mail has a new version, so the new transaction has an id of its own);
- entered in two different ways: one transaction and one conflict to choose in, never two transactions.

### When something is wrong

| Case | Text (on the page; the first two also in the box on the home page) |
|:---|:---|
| Google no longer accepts the key (password changed, six months unused, permission taken back) | Gmail cần kết nối lại nên chưa đọc được thư mới. (button "Kết nối lại": no new file needed) |
| Nothing read for 3 days though the app ran | App chưa đọc được thư từ 22/12/2026. (then the last reason) |
| No network, or Google answers with an error | Không kết nối được với Gmail. App tự thử lại sau 15 phút. |
| Gmail API not enabled | Chưa bật Gmail API: làm lại bước 3, đợi vài phút rồi bấm “Đọc thư ngay”. |
| Wrong file | File này không phải file chìa khóa “Desktop app” tải từ Google. |
| Permission refused, or the attempt is older than 10 minutes | Chưa kết nối: bạn chưa cho phép hoặc trang đã hết hạn. Bấm “Kết nối với Gmail” lần nữa. |
| Windows does not give the key | Windows chưa cho đọc chìa khóa Gmail trên máy này. Khởi động lại máy rồi thử lại. |
| Read | Đã đọc thư: tự ghi 4 khoản, 2 khoản chờ xem lại. · Không có thư mới. |

API: `/api/wallets` gains `mail_tails`; `GET /api/bank-mail` (state and list), `POST /api/bank-mail/{id}` `{action: record|skip|reopen, …}`, `POST /api/bank-mail/read`. Connecting is only in the admin.

### How it talks to Google
Standard library only (`urllib`, `email`, `html.parser`), behind an adapter with a fake for tests; Google's client library would bring several packages for four requests. OAuth for desktop apps with PKCE and `state`; the answer comes back to the app's own address on `127.0.0.1` with a code that works once; it is used at once and the page leads on to a clean address. Scope `gmail.readonly`.
The client file's two values and the refresh token live in Windows Credential Manager of that machine: never in the database, a log, a URL of ours, a backup or a bundle. Kept only on this machine, not synced: from which day to read, the last run and its problem.

**Checked in Google's pages (2026-12-28)**: a Personal-mode project serves only the account that made it, needs no verification, shows no warning and is free of the 7-day limit; the kind cannot be changed later; a refresh token ends when the password changes (Gmail scopes) or after six months unused.
**Not said there, so tried first, before the code is written**: that Personal mode gives `gmail.readonly`, and that the way back may have a path. If the first fails: an "External" project set "In production", where Google shows a warning once. The layout of the three mails is taken from real ones, with made-up values in the tests.

## Where it all goes
- **Sync**: `finance.budget`, `finance.recurring`, `finance.recurringturn`, `finance.bankmail` ("Ngân sách", "Khoản lặp lại", "Lần đến hạn", "Thư ngân hàng") travel as transactions do; the bundle format stays, the other machine updates the app first. In a conflict amount, wallet, type and category are one choice, as they are for a transaction.
- **Migrations** only add tables and one wallet column. No new dependency. **Export**: `wallets.md` and `ledger.md` as today; the new records join the full export (step 8 of the list).
- **Privacy**: finance is never NSFW, so everything answers the same with and without the PIN. Addresses hold ids, dates and fixed words only; logs ids and counts. Google learns only that the app asks for the mails of three senders. The canary gains each new record, page and endpoint.
- Every write goes through a service with the outbox; one that changes nothing writes nothing.

## Tests (written first)
Reports: week bounds over a year's end, 60 and 61 months, this period up to today, the row tables, wallet start and end against the balance, links with the period. Budgets: the amount that holds for a month (property test against a list by hand), only this month, past and far months, spent with children, 79, 80, 100
and 101%, all or none, both machines. Repeats: days that do not exist, every 2 weeks and 3 months, long absence, a changed schedule, the look-alike and its near misses, each action twice, both machines. Mails: each kind from made-up mails, every wrong form is "not read", forged and unchecked senders, foreign amounts, what is remembered and forgotten, deleted and brought back,
trash and spam, 201 mails, a lost permission, no key or token in logs, pages, database and bundles; two machines in every order of reading, entering and syncing. The walk-throughs, every text, canary, migrations both ways.

## Looked at (2026-12-28)
- **Actual** lists what is expected and links a real transaction to it when the day is within 2 days and the amount about the same; its schedules can also enter by themselves. Taken: expected and real are two things that get linked. Not taken: linking or entering without a press (owner: repeats only remind).
- **Firefly III** creates the transactions of a repeat by itself (search summary, its pages could not be opened): rejected for the same reason.
- Rejected: a budget row for every month (typing the same numbers twelve times); entering waiting mails with a category "Chưa rõ" (reports and budgets would be wrong without anyone noticing); keeping mails apart on each machine (skipping one here would leave it waiting there); a rule editor for categories (one more thing to learn; the last choice is the rule).

## Not included
One budget for the whole month, what is left carried over, Windows notifications, forecasts, repeats across currencies, money coming in (no such mail was found; "Đối chiếu" shows what is missing), other banks, gold and crypto, charts (Phase 9).

Decisions (owner, 2026-12-27): reports for a week, several months and a year; a budget per category per month; repeats remind and the owner confirms; transactions from bank e-mails, MBBank first, entered at once, those without a category in "Cần xem lại"; a foreign payment waits with an amount worked out from the last one; Gmail API, read-only, Personal mode, three senders, fixed rules, never an AI; a MoMo top-up is a transfer.
Decisions (owner, 2026-12-28): the spec as written; a mail that waits counts in no balance; card and MoMo shops are remembered, a transfer to a person is asked each time unless ticked; what is left of a budget is not carried over; reminders only inside the app;
when Slice 4 is reached, Claude may look at three real mails for their layout (no value copied), and the owner signs in and tries "Xem thử".
