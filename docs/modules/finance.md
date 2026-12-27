# Finance (`finance`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 6 builds this module in
slices ([roadmap.md](../roadmap.md) → Phase 6): wallets and categories (1), ledger
entries (2), the monthly report (3).

## Purpose
The owner's money: the wallets it sits in (cash, bank accounts, e-wallets, cards), in
several currencies; what comes in and goes out, by category; and a monthly report. A
ledger (brief §6.2): a wallet's balance is its opening balance plus its posted entries.
Budgets and recurring entries come later (brief §6.2).

## NSFW
Never: the whole module shows and works without the PIN (owner, 2026-12-22). Rules: [privacy.md](../privacy.md).

## Slice 1 — Wallets and categories

### What the owner gets
In admin and the API: add wallets with a name, a type, a currency, an
opening balance and the date it counts from; mark a wallet closed; keep a tree of
income and expense categories, seeded with a short Vietnamese list the owner renames,
adds to or deletes from. Wallets are found by search and dedup and export
to markdown. Ledger entries and balances that move come in slice 2.

### Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `Wallet` (Ví) | `Entry` | `wallet_type` (`WalletType`), `currency` (FK `vault.Currency`, PROTECT), `opening_balance` (big int, minor units, may be negative), `opened_on` (date), `closed` (bool, default false), `note` (text) | Names, tags, favourite, trash from the vault |
| `Category` (Danh mục) | — (a list, not an entry) | `name` (text ≤ 50), `normalized` (hidden), `flow` (`CategoryFlow`), `parent` (FK self, PROTECT, null), `seeded` (bool, read-only), `rev` | Unique normalised name among siblings (same flow and parent) |

- `WalletType` (Loại ví): Tiền mặt, Ngân hàng, Ví điện tử, Thẻ tín dụng, Tiết kiệm, Đầu
  tư, Khác. The type only groups and sorts; no rule depends on it.
- **Amounts** are whole numbers of the currency's minor unit (VND 0 decimals, USD 2:
  "12.34" USD is stored as 1234), so sums in the database are exact. The API and admin
  read and write them as decimal text ("1500000", "-12.34"), never as floats. A value
  with more decimals than the currency has is refused (VND "1000.5"), as is one of
  10^15 minor units or more either way. `vault.Currency.minor_units` comes from ISO
  4217 ([vault.md](vault.md) → Slice 8).
- The **opening balance** (Số dư đầu) is what the wallet held on `opened_on` (Ngày bắt
  đầu, default when a wallet is added: today in Asia/Ho_Chi_Minh). Changing it later
  needs a date, not after today ("Ngày bắt đầu không được sau hôm nay.": the balance would already count money of a later day). An empty or null date on a change is refused ("Ngày bắt đầu phải từ
  01/01/1900 đến 31/12/2100."), never turned into today, because slice 2 computes
  balances from it. Negative balances are allowed (a credit card or a loan owes money).
- **Currency** is fixed from creation, entries or not (owner, 2026-12-21; the other machine
  may be adding the first entry). A wallet with a wrong currency and no entries is deleted
  and added again.
- **Closed** (Đã đóng): an account the owner no longer uses. It stays with its history,
  sorts last, and slice 2 refuses new entries in it. Closing is not trashing.
- **Categories** (`CategoryFlow`: Chi (expense), Thu (income)) are two levels at most:
  a top category ("Ăn uống") and its children ("Cà phê"). A child has the flow of its
  parent; a category with children cannot become a child. A transfer between wallets is
  a kind of ledger entry (slice 2), not a category.
- Seeded categories (fixed ids and the fixed `SEED_REV`, a data migration, like the
  platforms): Chi: Ăn uống, Đi lại, Nhà ở, Hóa đơn, Mua sắm, Giải trí, Sức khỏe, Giáo
  dục, Quà tặng, Khác; Thu: Lương, Thưởng, Lãi, Được cho, Khác. The owner renames,
  moves and deletes them like any other.

### Use cases (services)
Every write works without the PIN. `mode` is taken only where a wallet or a reference row is looked up
through a mode-aware selector.
- `create_wallet(*, mode, now, names, wallet_type, currency_id, opening_balance,
  opened_on, note)`: at least one name, the first primary (`vault.add_names`); the
  currency through `vault.get_reference`; the amount rules above; through
  `vault.create_entry`.
- `update_wallet(entry_id, *, mode, now, changes)`: only the keys given (`wallet_type`,
  `currency`, `opening_balance`, `opened_on`, `closed`, `note`); an empty change writes
  nothing; the currency may only be sent unchanged (`WalletCurrencyFixed`); through
  `vault.save_with_stamp`. Names, tags, trash and restore use the vault's shared
  endpoints and services.
- `create_category(*, name, flow, parent_id)`, `update_category(category_id, *,
  changes)` (keys `name`, `parent`: rename and move; the flow never changes),
  `delete_category(category_id)`: the tree rules above; the name trimmed, NFC,
  1–50 characters with a letter or digit, unique among siblings
  (`DuplicateCategoryName`); a category with children is not deleted
  (`CategoryInUse`; slice 2 adds "used by an entry"). Writes through `insert_record`,
  `save_record`, `delete_record` (the outbox).

### Reads (selectors)
- `list_wallets(*, mode, wallet_type, currency_id, closed, tag_ids)`: open wallets
  first, then by type in the order above, then by primary name in Vietnamese order
  (`shared.text`); through `entry_rows`. No paging in the API: a person has tens of
  wallets.
- `get_wallet(entry_id, *, mode)`: hidden, trashed and missing look alike.
- `list_categories(*, mode, flow)`: top categories in Vietnamese order, each followed by
  its children in Vietnamese order.
- `get_category(category_id, *, mode)`.
- Search: module search `module="finance"`; the search source adds the note. Dedup
  kind `finance.wallet` (two wallets may share a name: dedup warns, never blocks).

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/wallets` | List (query `type`, `currency`, `closed`, `tags`) |
| POST | `/api/wallets` | Create |
| GET | `/api/wallets/{id}` | Detail: the fields, the currency's code and minor units, names, tags |
| PATCH | `/api/wallets/{id}` | Change |
| GET | `/api/categories` | The tree (query `flow`) |
| POST | `/api/categories` | Add `{name, flow, parent}` |
| PATCH | `/api/categories/{id}` | Rename or move `{name, parent}` |
| DELETE | `/api/categories/{id}` | Delete (204; 400 when it has children) |

Admin: wallets through the services with the shared admin
kit (trash on delete, primary-name field, live rows only), amounts typed as decimal
text; categories added, renamed, moved and deleted there through the services.

### How the owner uses it (admin)
- **Thêm ví**: Tài chính → Ví → Thêm. Tên "Tiền mặt", loại Tiền mặt, tiền tệ đã chọn
  sẵn VND, số dư đầu `1500000` (help text: "Ví dụ: 1500000 (VND), -12.34 (USD); số âm
  cho thẻ tín dụng hay khoản nợ; không dùng dấu ngăn hàng nghìn"), ngày bắt đầu để trống
  = hôm nay. Typing `1.500.000` is refused with that same guidance, never guessed.
- **Danh sách ví**: open wallets first, grouped by type; the balance column reads
  `1 500 000 VND` (digits grouped by spaces, for reading only); filters by type,
  currency (only the currencies its wallets use) and "Đã đóng". Editing a wallet, the
  date is required (its help text says so; "Để trống: hôm nay" is on the add form only).
- **Danh mục**: the name has the help text "Ví dụ: Cà phê. Tối đa 50 ký tự, không trùng
  tên với danh mục cùng cấp." (Phase 8 review). The list reads as the tree (each top
  category followed by its children,
  in Vietnamese order) with a filter Thu/Chi; the parent picker shows "Chi · Ăn uống",
  only top categories of the same flow, and says why it is empty for a category that
  has children. Deleting a category that has children names those children.
- Every message the owner reads is Vietnamese (the module's errors included), and
  admin and API show the same text (one message per rule, in the service).

### Export
`wallets.md`: Tên · Tên khác · Loại · Tiền tệ · Số dư đầu (decimal text with the
currency code) · Ngày bắt đầu · Đã đóng · Tag · Yêu thích · Ghi chú. Categories export
with the ledger (slice 2).

### Privacy notes
- Nothing here is hidden: wallets still read through `entry_rows` / `get_entry` (the one
  shared filter), categories through a selector without a mode.
- Model `__str__` returns the id (wallets and categories).
- Sync: a received category goes through the tree rules before it is written (a check
  registered in `vault.record_checks`, [sync.md](sync.md) → Slice 4); a refusal is a
  clash in the conflict queue. Two machines that each move one top category under the
  other would otherwise make a loop with no root.
- Canary: wallets of each type with the canary in names and notes, one closed, one
  trashed; an owner-made category and a child named with the canary; probes for every
  endpoint and filter, writes included.

### Tests (written first)
Amount parsing and formatting per minor units (property test: format then parse returns
the same value for 0, 2 and 3 decimals; too many decimals and the bound refused);
currency change keeps the value or is refused; reads and writes without the PIN answer in full; list
order and filters; the category tree rules (two levels, same flow, unique among
siblings, no delete with children); seeded categories with fixed ids and `SEED_REV`;
the outbox (`SYNC_TABLE`: `finance.wallet` an entry, `finance.category` a record);
search and dedup; export; admin through services; canary;
migrations forward and back to zero.

### Deferred
- Ledger entries, balances that move, "no entries in a closed wallet", "currency fixed
  once a wallet has entries", "category used by an entry": slice 2. Monthly report and
  totals across currencies: slice 3.
- Budgets and recurring entries (brief §6.2).
- Wording, for slice 1b (messages): an emptied date on a change answers the range
  message; a plain "Cần ngày bắt đầu." would read better. The admin currency filter
  shows Vietnamese names while the list shows codes.
- Owner-added currencies (gold, crypto, reward points): not in Phase 6; a slice of their
  own when the owner needs them.

Decisions (owner, 2026-12-13): app label `finance`; no owner-added currencies in Phase 6; categories two levels with a fixed flow
and the seeded list above; the seven wallet types above; "Đã đóng" on wallets;
Finance shows without the PIN
(owner, 2026-12-22).
Settled in review (Claude, 2026-12-13, under the owner's rules of that day: technical
choices are Claude's, the owner's experience is part of done): trailing zeros fit on a
currency change; Vietnamese messages for this module; the admin walk-through above; the
sync tree check; a date is required when a wallet's date is changed (round 2).

## Slice 1b — Vietnamese for the older modules

### What the owner gets
Every word the owner reads in admin and in the commands of `vault`, `users`, `fiction`,
`film`, `people`, `portability` and `sync` is Vietnamese, as finance already is (owner,
2026-12-13; [workflow.md](../workflow.md) → Definition of Done): field names, columns,
filters, page titles, help texts with an example where the owner types a value, every
error and refusal, Django's own admin texts, and what the commands print. Nothing about
what is stored, shown or hidden changes; only words. A guard test keeps every later
module the same.

Survey (verified 2026-12-13, by introspection and by posting bad values in admin):
~150 field, column and filter names fall back to English (`Chapter count`, `Birth
year`, `single choice`…); ~45 service errors are English; every database rule shows
Django's `Constraint “fiction_fiction_year_range” is violated.`; Django 6.1.4's
Vietnamese catalogue misses ~40 admin texts (`Please correct the errors below.`, the
`Run` button, the delete confirmation) and some form messages; five commands print
English.

### In scope, out of scope
- In: model, field and app names (`verbose_name`), help texts, choice labels, admin
  columns, filters, form labels and messages, `public_message` of every domain error
  (admin and API answer the same text), constraint messages, Django's missing admin
  and form texts, management command `help`, argument help, prompts and output.
- Out (read by agents, not the owner): log lines (English, ids only), API operation
  summaries in the OpenAPI docs, programmer-error exceptions (`ValueError`/`TypeError`
  for a wrong call), the per-field details of the API's 422 answers (the UI phase
  writes its own field messages), Django's built-in command options (`--verbosity`…),
  Django's debug pages.
- English words stay where they read better (owner, 2026-12-13: "not everything has
  to be Vietnamese"): the everyday terms the owner already uses (tag, link, handle,
  ID, follow / unfollow, PIN, NSFW, passphrase, Extra, HE / BE) and technical names
  (PowerShell, `.env`, `PV_DATA_DIR`, file and command names). A translation that reads
  stiffer than the English word is a review finding too, not only an English leftover.
- On screen there is no "công khai" / "riêng tư", only NSFW and "Nhập PIN để …" (owner, 2026-12-22);
  code, logs and docs keep `PUBLIC`/`PRIVATE` for the mode.
- Admin home: "Vault" → "Dữ liệu chung"; "Users" → "Đăng nhập", its model "tài khoản
  đăng nhập", apart from the social "Tài khoản" in Người (owner, 2026-12-13).
- Django's missing texts: a project catalogue in `backend/locale/vi/LC_MESSAGES/`
  (new folder approved by the owner, 2026-12-13).

### Rules
1. **Labels.** Every model in `apps.*` has an explicit `verbose_name` and
   `verbose_name_plural`; every app has an explicit `verbose_name`; every field the
   owner can see (editable, or named in a `ModelAdmin`'s `list_display`, `list_filter`,
   `fields` or `readonly_fields`) has an explicit Vietnamese `verbose_name`, lower case
   (admin capitalises it); every admin column method has `description` and every list
   filter a `title`. Labels follow [glossary.md](../glossary.md).
2. **Help texts.** A field where the owner types free text or a number has a help text
   with an example (the list below); a date (the admin's calendar picker) states only its
   limit or its empty meaning; a choice or a tick box has one only when its effect is
   not obvious.
3. **Messages.** Every `public_message` and every message an admin view, form or
   command shows is a Vietnamese sentence ending with a full stop, fixed per rule (never
   a record's value: [privacy.md](../privacy.md)), and says what to do when the owner
   can fix it. One rule, one text: when a database constraint, a form and a service
   state the same rule, they show the same constant (defined next to the model, the
   service's `public_message` uses it).
4. **Constraints.** Every `CheckConstraint` and `UniqueConstraint` in `apps.*` has a
   Vietnamese `violation_error_message` (finance's too). The change is state-only
   (`AlterConstraint`, `AlterField`, `AlterModelOptions`): `sqlmigrate` prints no SQL
   and no table is rebuilt.
5. **Django's texts.** A project catalogue (`LOCALE_PATHS`) fills every text Django
   6.1.4's Vietnamese catalogue lacks (missing, empty or fuzzy) in `django.contrib.admin`
   (its JavaScript catalogue `djangojs` too: the date picker, the action alert)
   and in `django.conf`, except language names, the debug and welcome pages and the
   task states; it also fixes the two the owner sees most: "Hãy sửa lỗi bên dưới." (one
   or several errors), the action button "Chạy", and "Đăng xuất" for both of
   Django's logout texts. The compiled `.mo` is committed (a fresh checkout works without
   gettext tools) and the gate fails when it is older than the `.po`.
6. **Commands.** `help`, argument help, prompts and output of every command in
   `apps.*` are Vietnamese; confirmation words stay ASCII (`yes`, `RESET`).
7. **Raw names.** The owner never reads an internal name: the outbox and conflict lists
   (columns and the "loại bản ghi" filter) show record types through one label map that
   covers every record the outbox can name (`vault.entry` → "Bản ghi chính",
   `finance.category` → "Danh mục", the rest as today), never `vault.entry`; an unknown
   name reads "Bản ghi khác".
8. The API's messages are fixed
   texts, the same whatever the record (the fixed NSFW messages stay as they
   are); no count, name or value enters a message.

### How the owner uses it (admin and commands)
- **Thêm truyện** (Truyện → Thêm): Tên, Định dạng, Số chương ("Ví dụ: 120. Để trống
  nếu chưa biết."), Trạng thái, Tiến độ ("Ghi tự do, ví dụ: 15.5 hoặc Extra 2; tối đa
  50 ký tự."), Trạng thái phát hành, Năm ("Năm ra mắt, ví dụ: 2019."), Quốc gia, Ngôn ngữ
  gốc, Nhận xét, NSFW. Typing năm `3000` shows "Hãy sửa lỗi bên
  dưới." at the top and "Năm phải từ 1000 đến 2100, hoặc để trống." under the field.
- **Thêm người**: chiều cao `10` → "Chiều cao phải từ 50 đến 250 cm, hoặc để trống.";
  ngày 31 tháng 2 → "Sinh nhật cần có ngày và tháng có thật."
- **Nhóm tag**: deleting a group that still has tags → "Nhóm còn tag nên chưa xóa được:
  xóa các tag của nhóm trước."; ticking "Chỉ chọn một" while an entry has two of its
  tags → "Chưa đặt được “Chỉ chọn một”: có mục đang mang nhiều tag của nhóm này. Bỏ bớt
  tag ở các mục đó trước."
- **Xóa một mục**: the confirmation page, the `Chạy` button of actions and the theme,
  search and page links are Vietnamese.
- **Thay đổi chờ đồng bộ / Xung đột**: column and filter "Loại bản ghi" read "Bản ghi
  chính", "Danh mục"…; "Thay đổi" reads "tạo / sửa", "xóa hẳn".
- **`reset_pin`** in PowerShell: "Gõ RESET để quên PIN hiện tại: "; anything else →
  "Chưa thay đổi gì."; done → "Đã quên PIN. Đăng nhập rồi đặt PIN mới tại
  /privacy/pin/."
- **Finance leftovers** (slice 1 → Deferred): emptying a wallet's date on a change
  answers "Cần ngày bắt đầu."; the currency filter reads "VND · Đồng Việt Nam", the code
  first as in the list.

### Labels (field → nhãn; help text in quotes)
- `vault` Entry ("mục"): nsfw NSFW ("Bật: mục này bị ẩn, chỉ
  thấy sau khi nhập PIN."); rating điểm ("Từ 1 đến 10; để trống nếu chưa chấm.");
  favorite yêu thích; updated_at sửa lần cuối. EntryName ("tên của mục"): entry mục,
  text tên, language ngôn ngữ, is_primary tên chính. TagGroup ("nhóm tag"): name tên,
  single_choice chỉ chọn một ("Bật: mỗi mục chỉ mang một tag của nhóm, ví dụ Kết thúc:
  HE hoặc BE."), position thứ tự ("Số nhỏ đứng trước, ví dụ: 0."). Tag ("tag"): group
  nhóm, name tên. EntryTag ("tag của mục"): entry mục, tag tag. Country ("quốc gia"),
  Language ("ngôn ngữ"), Currency ("tiền tệ"): code mã, alpha3 mã 3 chữ, symbol ký hiệu,
  minor_units số chữ số thập phân, name_vi tên tiếng Việt, name_en tên tiếng Anh, common thường
  dùng ("Bật: đứng đầu danh sách chọn."). SyncChange: entity loại bản ghi, entity_id ID
  bản ghi, base_rev phiên bản trước, rev phiên bản, operation thay đổi (choices tạo /
  sửa, xóa hẳn: the one place for `OPERATION_LABELS`), created_at lúc tạo, sent_at lúc
  gửi, bundle gói số.
- Work (fiction and film): country quốc gia, original_language ngôn ngữ gốc, year năm
  ("Năm ra mắt, ví dụ: 2019."), release_status trạng thái phát hành, status trạng thái,
  progress tiến độ ("Ghi tự do, ví dụ: 15.5 hoặc Extra 2; tối đa 50 ký tự."), review
  nhận xét. Fiction: format định dạng, chapter_count số chương ("Ví dụ: 120. Để trống
  nếu chưa biết."). Film: format định dạng, style hình thức, adapted_from chuyển thể
  từ. Episode ("tập"): film phim, season mùa, number số tập, title tên tập ("Ví dụ: Tập
  đặc biệt; tối đa 200 ký tự."), watched đã xem, watched_on ngày xem.
- `people` Person: role loại người, country quốc gia, gender giới tính, birth_year năm
  sinh ("Ví dụ: 1995."), birth_month tháng sinh, birth_day ngày sinh ("Sinh nhật cần cả
  ngày và tháng."), height_cm chiều cao (cm) ("Ví dụ: 170."), weight_kg cân nặng (kg)
  ("Ví dụ: 60."), note ghi chú. Relationship ("mối quan hệ"): person_a người thứ nhất,
  person_b người thứ hai, kind kiểu quan hệ, in_contact còn liên lạc, description mô tả
  ("Ví dụ: anh họ, bạn đại học; tối đa 200 ký tự."). Platform: name tên, seeded có sẵn.
  Account: platform nền tảng, handle handle ("Ví dụ: @tenkenh."), external_id ID ("Mã số
  của tài khoản trên nền tảng, nếu biết."), url link ("Ví dụ:
  https://www.tiktok.com/@tenkenh."), holder người sở hữu, note ghi chú. FollowDecision:
  account tài khoản, status quyết định, decided_on ngày ("Không sau hôm nay."), reason
  lý do, seen_at nơi thấy ("Ví dụ: video gợi ý trên TikTok."). Credit: work tác phẩm,
  person người, role vai trò, character nhân vật, position thứ tự.
- `sync` Machine: name tên máy. ReceivedBundle: machine máy gửi, sequence gói số,
  received_at lúc nhận, applied_at lúc áp dụng, given_up_at lúc bỏ hẳn.
  SyncProblem: machine máy, kind vấn đề,
  sequence gói số, seen_at lúc thấy. Conflict: entity loại bản ghi, entity_id ID bản
  ghi, kind loại xung đột, machine máy kia, sequence gói số, local_rev phiên bản máy
  này, incoming bản máy kia, detected_at lúc phát hiện, closed_at lúc đóng, closed_how
  cách giải quyết. Tombstone: entity, entity_id, rev as above, deleted_at lúc xóa.
  AppliedChange ("thay đổi đã áp dụng"): machine máy gửi, sequence gói số, entity,
  entity_id as above, revs phiên bản. GiveUp ("lần bỏ gói"): machine máy, from_sequence
  từ gói, before_sequence đến trước gói, asked_at lúc hỏi, asked_in hỏi trong gói,
  declared_in báo trong gói, resent_in gửi lại trong gói.
- Admin columns and forms: the shared name field (`NamedEntryForm.name`) tên; the tag
  list's group column nhóm; every other column reuses its field's label.
- Apps: fiction Truyện, film Phim, people Người, portability Xuất dữ liệu, sync Đồng
  bộ (unchanged); vault and users per the question above.

### Messages (class or constraint → text)
- `vault`: VaultError "Yêu cầu bị từ chối."; NotFoundError "Không tìm thấy.";
  NsfwNeedsPin "Nhập PIN để thêm, đánh dấu hoặc bỏ dấu NSFW."; KindCannotBeNsfw "Chỉ truyện,
  phim, người, tài khoản và bộ sưu tập đánh dấu NSFW được."; InvalidRating and `vault_entry_rating_range` "Điểm là
  số nguyên từ 1 đến 10, hoặc để trống."; InvalidName "Tên cần có chữ hoặc số, tối
  đa 500 ký tự."; LastNameRequired "Mục cần giữ ít nhất một tên: thêm tên khác trước
  khi xóa tên này."; DuplicateName and `vault_entryname_unique_per_entry` "Mục này đã
  có tên đó (không phân biệt chữ hoa, chữ thường và dấu câu)."; InvalidReferenceName
  "Tên cần có chữ hoặc số, tối đa 100 ký tự."; InvalidTagName "Tên nhóm hoặc tag cần có
  chữ hoặc số, tối đa 100 ký tự."; DuplicateTagName "Đã có nhóm tên này, hoặc trong
  nhóm đã có tag tên này."; GroupNotEmpty, GroupHasMultiTagEntries as in the
  walk-through; HiddenTagName the fixed "Đã có trong mục NSFW"; InvalidWorkValue "Tác phẩm cần có tên; năm (nếu có) từ 1000 đến
  2100; tiến độ tối đa 50 ký tự; trạng thái phải có trong danh sách.";
  `vault_entryname_one_primary` "Mỗi mục chỉ có một tên chính.";
  `vault_tag_unique_per_group` "Nhóm này đã có tag tên này."; `vault_entrytag_unique`
  "Mục này đã mang tag này."
- `fiction`, `film`: `*_year_range` "Năm phải từ 1000 đến 2100, hoặc để trống.";
  InvalidFictionValue "Định dạng truyện không có trong danh sách, hoặc số chương nhỏ
  hơn 0."; InvalidFilmValue "Định dạng hoặc hình thức phim không có trong danh sách,
  hoặc truyện gốc không đúng."; InvalidEpisodeRange "Mùa và số tập bắt đầu từ 1;
  tập đầu không lớn hơn tập cuối; mỗi lần thêm tối đa 500 tập."; InvalidEpisodeValue
  "Tên tập tối đa 200 ký tự; ngày xem chỉ có khi tập đã xem.";
  `film_episode_unique_number` "Phim đã có tập này trong mùa này.";
  `film_episode_numbers_from_one` "Mùa và số tập bắt đầu từ 1.";
  `film_episode_date_only_if_watched` "Chỉ ghi ngày xem khi tập đã xem."
- `people`: InvalidPersonValue "Người cần có tên và loại người; năm sinh từ 1000 đến
  2100, chiều cao từ 50 đến 250 cm, cân nặng từ 20 đến 300 kg; sinh nhật cần ngày và
  tháng có thật."; `people_person_birth_year_range` "Năm sinh phải từ 1000 đến 2100,
  hoặc để trống."; `people_person_birthday_month_and_day` "Sinh nhật cần có ngày và
  tháng có thật."; `people_person_height_range`, `people_person_weight_range` as in the
  walk-through ("Cân nặng phải từ 20 đến 300 kg, hoặc để trống."); OnlyOneMe and
  `people_person_one_me` "Đã có một “Chính tôi” (xem cả trong thùng rác)."
  InvalidRelationship "Mối quan hệ nối hai người khác nhau, có kiểu quan hệ trong danh
  sách và mô tả tối đa 200 ký tự."; DuplicateRelationship and
  `people_relationship_unique` "Hai người này đã có mối quan hệ kiểu này.";
  `people_relationship_ordered_pair` "Mối quan hệ nối hai người khác nhau.";
  InvalidAccountValue "Tài khoản cần có tên và ít nhất một trong handle, ID, link (bắt
  đầu bằng http:// hoặc https://); handle và ID tối đa 100 ký tự, link tối đa 500.";
  `people_account_has_identity` "Cần ít nhất một trong handle, ID, link.";
  AccountExists and `people_account_unique_external_id` "Nền tảng này đã có tài khoản
  mang ID này."; InvalidPlatformName "Tên nền tảng cần có chữ hoặc số,
  tối đa 50 ký tự."; DuplicatePlatformName "Đã có nền tảng tên này."; InvalidCredit
  "Vai trò phải hợp với tác phẩm (truyện: tác giả, họa sĩ, khác; phim: đạo diễn, biên
  kịch, diễn viên, khác); chỉ diễn viên có nhân vật, tối đa 100 ký tự; thứ tự từ 1 trở
  lên."; DuplicateCredit and `people_credit_unique` "Người này đã có vai trò này
  trong tác phẩm."; `people_credit_character_only_for_actors` "Chỉ diễn viên mới có
  nhân vật."; InvalidDecision "Quyết định follow cần trạng thái trong danh sách và ngày
  không sau hôm nay; lý do và nơi thấy tối đa 500 ký tự."
- `portability`: CrossSiteExportRefused "Mở trang xuất từ chính app này để xuất dữ liệu."
- `sync`: BundleError "Không dùng được gói này."; UnreadableBundle "Không mở được gói
  này: file hỏng, chưa tải xong hoặc thiếu chìa khóa."; UnknownBundleFormat "File này không phải
  gói đồng bộ mà app biết."; NewerSchema "Gói này do bản app mới hơn tạo: cập nhật app
  trên máy này trước."; setup's base error "Thiết lập đồng bộ không thành công.";
  machine name "Tên máy dài 1–20 ký tự, chỉ gồm a-z, 0-9 và dấu -, bắt đầu bằng chữ hoặc
  số (ví dụ: desktop, laptop)."; name fixed "Tên máy này đã nằm trong thư mục
  đồng bộ nên không đổi được nữa.";
  `sync_received_once` "Gói này đã nhận rồi."; `sync_one_open_conflict` "Bản ghi này
  đã có một xung đột đang mở."; `sync_one_tombstone` "Bản ghi này đã được ghi nhận là
  xóa hẳn."; `sync_one_open_give_up` "Máy này đã có một lần bỏ gói đang chờ."
- `users`: API "Sai tên đăng nhập hoặc mật khẩu.", "PIN không đúng." (one text with the PIN screen), "Chưa đăng nhập.",
  "Kiểm tra bảo mật (CSRF) không thành công: tải lại trang rồi thử lại.";
  `users_single_account`, `users_is_owner_true` "App chỉ có một tài khoản đăng nhập."
- `finance` constraints: the matching `public_message` (opening balance: "Số tiền quá
  lớn."; date range: the date message; category rules: theirs).

### Commands (help · prompts · output)
- `load_reference_data`: "Thêm các quốc gia, ngôn ngữ và tiền tệ còn thiếu (tên bạn đã
  đổi được giữ nguyên)." · "Đã nạp dữ liệu tham chiếu."
- `rebuild_search_index`: "Dựng lại chỉ mục tìm kiếm từ mọi mục." · "Đã dựng lại chỉ
  mục tìm kiếm."
- `reset_pin`: "Quên PIN hiện tại để đặt PIN mới bằng mật khẩu tài khoản."; `--yes`
  "Không hỏi xác nhận (dùng cho test)."; prompts and output as in the walk-through; no
  PIN → "Chưa có PIN nào; không thay đổi gì."
- `backup_now`: "Tạo và kiểm tra một bản sao lưu mã hóa của máy này."
- `restore_backup`: "Liệt kê hoặc khôi phục các bản sao lưu mã hóa của máy này.";
  `name` "Tên file sao lưu (xem bằng --list)."; `--list` "Liệt kê các bản sao lưu.";
  `--yes` "Không hỏi xác nhận."; `--give-up` "Khôi phục và bỏ hẳn các gói của máy này
  mà bản sao lưu không có (xem hướng dẫn)."
- `sync_now`: "Gửi các thay đổi đang chờ của máy này và nhận gói của máy kia."
- `sync_setup`: "Bật đồng bộ cho máy này và tạo hoặc lấy chìa khóa trong thư mục đồng bộ.";
  `--name` "Tên máy này (để trống để app tự đặt)."

### Tests (written first)
A guard test over every app in `apps.*` (finance included) for rules 1, 3, 4 and 6:
explicit labels (a label equal to Django's default from the field or class name fails),
a Vietnamese letter (one with a diacritic) in every `public_message`, constraint
message and command `help`; the walk-throughs above as admin and command tests; each
listed message asserted where it is raised; the record label map covers every
outbox name; the catalogue: every Django text in rule 5's set (computed from Django's
own `.po` files, so an upgrade that adds texts fails the test) has a Vietnamese
translation at runtime; the gate step for a stale
`.mo`; migrations are state-only (`sqlmigrate` empty) and reversible to zero; the
canary scan unchanged.

### Deferred
- The UI phase writes its own field messages for the API's 422 answers.
- Wording nits left by review (for the next slice that touches these files): the
  conflict confirmation button still reads "Xoá hẳn" (`conflict_confirm.html`, the spec
  spells "xóa"); the account and follow-decision forms show the date message for every
  `InvalidDecision` (a reason over 500 characters after normalisation reads as a date
  error); `compile_messages.py --po` is unused.

Decisions (owner, 2026-12-13): the scope above; familiar English words stay where they
read better; "Dữ liệu chung" and "Đăng nhập" on the
admin home; the `backend/locale/` folder. Settled in review (Claude, 2026-12-13): the
outbox detail page shows the record label; one text per rule in the admin forms too
(identity, decision date, credit role, PIN: "PIN không đúng."); the name field's example
per form; language and currency name examples of their own; the `djangojs` catalogue.
Settled by Claude (technical): labels on the
models (state-only migrations, one source for forms, columns and filters); Django's
gaps through a gettext catalogue with a committed `.mo` built by a stdlib script (no
gettext tools on Windows, no new dependency); the guard test.

## Slice 2 — Ledger entries

### What the owner gets
In admin and the API: record money that comes in (Thu), goes out (Chi) or
moves between two of the owner's wallets (Chuyển tiền), each in its wallet's currency,
with the exchange rate shown when the two wallets' currencies differ. Every wallet shows
its balance (opening balance plus its entries) in the list, the API and the export; the
ledger lists newest first with filters by wallet, type, category and month; the export
gains `ledger.md`. The guards slice 1 left for now: no entry in a closed wallet, the
currency fixed once a wallet has entries, a category used by an entry is not deleted.

On screen a ledger entry is a "giao dịch", the word of the owner's bank apps.

### Model
| Model | Kind | Fields |
|:---|:---|:---|
| `LedgerEntry` (Giao dịch) | A synced record with its own `rev` (as a credit), not an entry | `flow` (`LedgerFlow`), `wallet` (FK `Wallet`, CASCADE), `amount` (big int, minor units, > 0), `category` (FK `Category`, PROTECT, null), `to_wallet` (FK `Wallet`, CASCADE, null), `to_amount` (big int, minor units, null), `occurred_on` (date), `note` (text ≤ 200), `rev` |

Why this shape (Claude, technical): an entry would bring names, dedup, tags and trash to
thousands of rows that need none of them. A child row of its wallet would not fit a
transfer (two wallets), and every child write gives the wallet a new rev, so an expense
added on each machine offline would conflict on the wallet. With its own rev, two
machines adding entries never conflict.

- `LedgerFlow` (Loại): Chi `expense`, Thu `income`, Chuyển tiền `transfer`. Chi and Thu
  use the values of `CategoryFlow`, so "the category has the entry's flow" is one
  comparison.
- **Amounts are positive**: the type gives the direction. `amount` is in the minor units
  of `wallet`'s currency (for a transfer, what left `wallet`); the slice 1 amount rules
  apply (decimal text in and out, no more decimals than the currency has, below 10^15),
  plus "greater than 0".
- **Category** (Danh mục): a Thu or Chi entry has one, of its own flow, top level or
  child ("Ăn uống" or "Ăn uống › Cà phê"), always ("Khác" exists in both flows); a
  transfer has none.
- **Transfer** (Chuyển tiền): `to_wallet` (Đến ví) is another wallet; `to_amount` (Số
  tiền nhận) is in its currency. Same currency: `to_amount` equals `amount` (left empty,
  it takes `amount`; a different value is refused: a fee is its own Chi entry).
  Different currencies: `to_amount` is required: the owner types both amounts, as the
  bank shows them, and the app shows the rate; also when an edit turns a transfer between two wallets of one currency into one across currencies (`TransferAmountNeeded`, never the old amount). Thu and Chi have neither field.
- **Exchange rate** (Tỷ giá): derived, never stored (one fact, one place):
  `shared.money.display_rate` shows "1 USD = 25 400 VND", the currency worth more per
  unit on the left (so the number is ≥ 1), up to 4 decimals with trailing zeros dropped,
  whole digits grouped by spaces. Same currency: no rate.
- **Date** (Ngày): default today (Asia/Ho_Chi_Minh); not after today (a
  coming payment is recorded when paid); not before the `opened_on` of its
  wallet (both wallets for a transfer), because the opening balance is what the wallet
  held that day. The database also keeps 01/01/1900–31/12/2100.
- **Note** (Ghi chú): optional, trimmed, NFC, at most 200 characters.
- Database constraints (each with its Vietnamese message): amount and to_amount ranges;
  the shape (a transfer: no category, both `to_` fields; Thu/Chi: a category, no `to_`
  field); `to_wallet` ≠ `wallet`; the date range.

**Balance** (Số dư) of a wallet = `opening_balance` + Thu amounts + transfer `to_amount`s
into it − Chi amounts − transfer `amount`s out of it, over its visible entries (below):
an exact integer sum in the database, never a stored column (nothing to get out of
step, nothing extra to sync). No entry is dated after today, so it is today's balance.

**Visible entries**: an entry is visible when every
wallet it names is live (not in the trash), the link rule of `vault.visible_links`. A
wallet in the trash takes its entries out of every list, balance and export, transfers
too. Since a wallet with entries is not trashed any more (below), that state only comes
from the other machine (an entry added there to a wallet trashed here) and ends when the
wallet is restored.

**Guards that span records** (all in services):
- An entry that names a **closed wallet**, before or after the change, is not created,
  changed or deleted (`WalletClosed`). Closing a wallet is allowed whatever its balance.
- A wallet's **currency** never changes (`WalletCurrencyFixed`).
- A wallet that any entry names, on either side of a transfer, is neither trashed nor
  purged (`WalletHasEntries`; owner, 2026-12-21, replacing 2026-12-13: it changed the
  balances of the other wallets). Close it, or delete its entries first. The vault asks
  through a registry (`vault.delete_guards`, by kind) in `trash_entry` and `purge_entry`;
  `empty_trash` leaves such a wallet in the trash and purges the rest.
- A wallet's **`opened_on`** does not move after its earliest entry, visible or not
  (`WalletStartAfterEntries`). Its opening balance changes freely (the balance follows).
- A **category** with children is not deleted (`CategoryInUse`, as now; checked first),
  nor one used by an entry (`CategoryHasEntries`, from the PROTECT). Renaming and
  moving a used category are allowed: its flow never changes, so its entries stay valid.

### Use cases (services)
No write needs the PIN; ids resolve through the selectors (a trashed or missing wallet, category or entry is 404).
- `create_ledger_entry(*, mode, now, flow, wallet_id, amount, category_id=None,
  to_wallet_id=None, to_amount=None, occurred_on=None, note="")`: amounts as decimal
  text; through `insert_record`.
- `update_ledger_entry(entry_id, *, mode, now, changes)`: keys `flow`, `wallet`,
  `amount`, `category`, `to_wallet`, `to_amount`, `occurred_on`, `note`; only the keys
  given; the merged result is checked by the same function as a new entry (a PATCH that
  turns a transfer into Chi sends `category` and `to_wallet: null`, `to_amount: null`
  too); on a transfer between wallets of one currency a `to_amount` not given follows
  `amount` (it is not the owner's figure there); a `wallet` (or `to_wallet`) of another
  currency needs its amount given again (`LedgerAmountNeeded`); an explicit null `occurred_on` is refused; an empty change
  writes nothing; through `save_record`.
- `delete_ledger_entry(entry_id, *, mode)`: for good (records have no trash), through
  `delete_record`.
- `update_wallet` gains the start-date guard; `delete_category` the entry
  guard.

### Reads (selectors)
- `ledger_rows(*, mode)`: the visible entries above.
- `list_ledger_entries(*, mode, wallet_id, flow, category_id, date_from, date_to)`: newest
  first (date, then id, which grows with time); `wallet_id` matches either side; a top
  `category_id` includes its children; returns a queryset (the API pages it).
- `get_ledger_entry(entry_id, *, mode)`: `LedgerEntryNotFound` (404).
- `wallet_rows` annotates `balance` from `ledger_rows`, so `list_wallets`, `get_wallet`,
  the admin and the export read the same number.
- For the guards only: whether any entry names a wallet, and its earliest date, over every row (visible or not).

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/ledger` | Paged (`limit`, `offset`); query `wallet`, `flow`, `category`, `from`, `to` (dates) |
| POST | `/api/ledger` | Add `{flow, wallet, amount, category, to_wallet, to_amount, occurred_on, note}` |
| GET | `/api/ledger/{id}` | One entry |
| PATCH | `/api/ledger/{id}` | Change (keys above) |
| DELETE | `/api/ledger/{id}` | Delete for good (204) |

An entry reads `id, flow, wallet, amount, currency (code), category, to_wallet,
to_amount, to_currency (code or null), occurred_on, note`, amounts as decimal text.
`/api/wallets` (list and detail) gains `balance` (decimal text).

### Messages (class or constraint → text)
| Rule | Text |
|:---|:---|
| `InvalidLedgerValue` (wrong type, unknown key) | Thông tin giao dịch không hợp lệ. |
| `InvalidLedgerAmount` (format, zero, negative) | Số tiền là số dương, chỉ gồm chữ số và dấu chấm trước phần lẻ, ví dụ 45000 hoặc 12.34. Không dùng dấu ngăn hàng nghìn; VND không có phần lẻ. |
| amount ≥ 10^15 (service and constraints) | Số tiền quá lớn. (the slice 1 constant) |
| `InvalidLedgerCategory` (and the shape constraint) | Thu và Chi cần một danh mục cùng loại; Chuyển tiền không có danh mục. |
| `InvalidTransfer` (and the shape and wallet constraints) | Chuyển tiền cần một ví nhận khác ví chuyển; Thu và Chi không có ví nhận hay số tiền nhận. |
| `TransferAmountMismatch` | Hai ví cùng tiền tệ nên số tiền nhận phải bằng số tiền chuyển. Phí chuyển tiền ghi thành một khoản Chi riêng. |
| `TransferAmountNeeded` | Hai ví khác tiền tệ: nhập số tiền ví nhận được. |
| `LedgerAmountNeeded` | Ví mới khác tiền tệ: nhập lại số tiền. |
| `InvalidLedgerNote` (over 200 characters) | Ghi chú tối đa 200 ký tự. |
| `InvalidLedgerDate` (missing, after today) | Ngày giao dịch không được sau hôm nay. |
| date range constraint | Ngày giao dịch phải từ 01/01/1900 đến 31/12/2100. |
| `LedgerBeforeWalletStart` | Ngày giao dịch không được trước ngày bắt đầu của ví. Muốn ghi sớm hơn thì sửa ngày bắt đầu của ví. |
| `WalletClosed` | Ví đã đóng: bỏ chọn "Đã đóng" ở ví rồi mới ghi, sửa hay xóa giao dịch của ví. |
| `WalletCurrencyFixed` | Tiền tệ của ví không đổi được sau khi thêm ví. Hãy thêm ví mới với tiền tệ đúng; ví chưa có giao dịch thì xóa được. |
| `WalletHasEntries` | Ví đã có giao dịch nên không xóa được, vì số dư các ví khác sẽ sai. Không dùng nữa thì đánh dấu "Đã đóng" ở ví. |
| `WalletStartAfterEntries` | Ví có giao dịch trước ngày này: chọn ngày bắt đầu không sau giao dịch đầu tiên của ví. |
| `CategoryHasEntries` | Danh mục đang có giao dịch: chuyển các giao dịch đó sang danh mục khác trước. Giao dịch của ví trong thùng rác chỉ hiện lại khi lấy ví ra khỏi thùng rác. |
| admin, change form, emptied date | Cần ngày giao dịch. |

### Admin
- **Tài chính → Giao dịch**, newest first. Columns: Ngày · Loại · Ví · Danh mục · Số
  tiền · Ghi chú. A transfer reads "Ngân hàng A → Tiền mặt" and, across currencies,
  "100.00 USD → 2 540 000 VND"; other amounts "45 000 VND" (grouped, for reading). Filters:
  Loại; Ví (either side; open wallets first, as the wallet list); Danh mục (tree labels;
  a top category includes its children); a month picker on Ngày. No search box: notes
  are not searched in this slice (admin search puts the words in the URL).
- **Add form**: Loại (default Chi) · Ví (open, live wallets only, "Tiền mặt · VND", in
  wallet-list order; preselected when there is only one) · Số tiền · Danh mục ("Chi · Ăn
  uống", "Chi · Ăn uống › Cà phê", tree order, Chi first) · Đến ví · Số tiền nhận ·
  Ngày · Ghi chú. A small script (as `category-parent.js`) shows only the fields of the
  chosen type, and only categories of its flow; without it every field shows and the
  messages above say what to empty. Change form: the same, the date required, plus a
  read-only "Tỷ giá" for a transfer across currencies. Saving and deleting (the bulk
  action too) go through the services; a refusal shows its message on the form.
- Help texts: Số tiền "Ví dụ: 45000 (VND), 12.34 (USD). Luôn là số dương: Loại cho biết
  tiền vào hay ra. Không dùng dấu ngăn hàng nghìn."; Danh mục "Không biết chọn gì thì
  chọn Khác."; Số tiền nhận "Chỉ khi hai ví khác tiền tệ, ví dụ 2540000 khi đổi 100 USD
  sang ví VND. Cùng tiền tệ thì để trống."; Ngày "Để trống: hôm nay. Không sau hôm nay."
  (add form; change form: "Không sau hôm nay."); Ghi chú "Ví dụ: Cà phê với bạn. Tối đa
  200 ký tự.".
- **Ví**: the list's balance column becomes "Số dư" (today's balance) and each row links
  "Giao dịch" to the ledger filtered on it; the change form shows a read-only "Số dư
  hiện tại". "Đã đóng" gets the help text "Ví không dùng nữa thì chọn ô này. Ví đã đóng
  không nhận giao dịch mới. Ví đã có giao dịch thì chỉ đóng được, không xóa được."
  "Tiền tệ" is read-only on the change form and has the help text "Chọn đúng ngay từ đầu:
  thêm ví rồi thì không đổi được." on the add form. Deleting a wallet with entries (its
  page or the list action) shows `WalletHasEntries` with a link to its entries, as a
  used category does, and deletes nothing.
- Labels: model "giao dịch" (both); fields "loại", "ví", "số tiền", "danh mục", "đến
  ví", "số tiền nhận", "ngày", "ghi chú"; choices Chi, Thu, Chuyển tiền; columns and
  read-only fields "số dư", "giao dịch" (the wallet row's link), "số dư hiện tại", "tỷ
  giá"; filter titles "loại", "ví", "danh mục".
- Empty states: with no open wallet the add form's Ví field reads "Chưa có ví đang dùng:
  thêm ví ở Tài chính → Ví trước." (help text, the field empty); the change form lists
  the entry's own wallets too. An empty ledger shows Django's "0 giao dịch".
- **Danh mục**: deleting one used by entries shows `CategoryHasEntries` on the
  confirmation page with a link to the ledger filtered on it (no count).
- Outbox and conflict lists: `finance.ledgerentry` reads "Giao dịch" (the label map).

### How the owner uses it (admin)
1. **Khoản chi**: Giao dịch → Thêm. Loại Chi, Ví "Tiền mặt · VND", Số tiền `45000`,
   Danh mục "Chi · Ăn uống › Cà phê", Ngày trống, Ghi chú "Cà phê sáng". Saved, it heads
   the list; in Ví, Tiền mặt reads 1 455 000 VND (it opened with 1 500 000).
2. **Lương**: Loại Thu, Ví "Ngân hàng A · VND", `20000000`, "Thu · Lương".
3. **Rút tiền mặt**: Chuyển tiền, Ví "Ngân hàng A", Đến ví "Tiền mặt", `2000000`, Số
   tiền nhận trống. Ngân hàng A goes down and Tiền mặt up by 2 000 000.
4. **Đổi tiền**: Chuyển tiền from "Ví USD · USD" `100` (saved as 100.00) to "Ngân hàng A
   · VND", Số tiền nhận `2540000`. The entry shows "Tỷ giá: 1 USD = 25 400 VND".
5. **Gõ sai**: `1.500.000` → the amount message; Chi with "Thu · Lương" → the category
   message; a closed wallet → `WalletClosed`; a date before the wallet's start →
   `LedgerBeforeWalletStart`, which says to move the wallet's start date.
6. **Xem một ví**: Ví → the row's "Giao dịch" link → the ledger of that wallet; pick a
   month on Ngày.

### Export
`ledger.md` ("Giao dịch"), newest first:
Ngày · Loại · Ví · Danh mục ("Ăn uống › Cà phê") · Số tiền ("45000 VND") · Đến ví · Số
tiền nhận · Tỷ giá · Ghi chú. Wallets by primary name. `wallets.md` gains "Số dư" after
"Số dư đầu". Entries of a wallet in the trash are left out, as everywhere.

### Privacy notes
- No search source and no dedup for entries (notes stay out of the search index in
  this slice). Logs carry ids only; `LedgerEntry.__str__` returns the id.
- Sync: `finance.ledgerentry` is a record with its own rev; rows apply as stored, with no
  record check: every rule above holds on each machine, and two machines' valid writes
  combine into a valid state except the known limits below. A received **wallet** is
  checked (2026-12-21): one with another currency than here, or one trashed or deleted
  there while entries here still name it, is held as a clash (retried after the rest of
  the bundle, so a wallet whose entries are deleted in the same bundle goes through). A
  category deleted on one machine while the other uses it offline: the existing PROTECT
  and missing-link paths hold it as a conflict.
- Known limits (both machines offline, each writing the same wallet): a wallet closed on
  one machine keeps an entry the other added; a start date moved later on one keeps an
  earlier entry from the other. Both need an edit of a wallet made while the other machine
  was offline.
- Canary: entries of each flow with the canary in the note, one in a closed wallet, one
  whose wallet is in the trash, one transfer across currencies; probes for every ledger
  endpoint and filter, writes included.

### Tests (written first)
Amount rules for entries (positive, decimals per currency, bound); the shape per flow
(category of the same flow, transfer wallets, `to_amount` same / different currency);
`display_rate` (direction, decimals, grouping; property test against the exact ratio);
the date rules (default today, not after today, not before either wallet's start);
balances (every flow, both sides of a transfer, a trashed other wallet, restore);
closed-wallet, currency and start-date guards on wallets; category delete with entries
and with children; update merges and `LedgerAmountNeeded`; list order and every filter;
the same answers without the PIN; outbox (`finance.ledgerentry` a
record, trash and purge of a wallet with entries refused); export columns; the admin walk-throughs above
through the services; the owner-text guard and the label map; canary; migrations
forward and back to zero.

### Deferred
- Monthly report and totals across currencies: slice 3. Budgets and recurring entries
  (brief §6.2). Import of bank statements: Phase 7 import.
- Searching notes, tags on entries, a payee field, a running balance per row,
  receipts (media, Phase 7): when the owner asks.
- Wording nits left by review: changing Đến ví to a wallet of another currency with
  Số tiền nhận left empty answers `LedgerAmountNeeded` ("nhập lại số tiền"), where
  `TransferAmountNeeded` would point at the right field; the canary's expense notes are
  identical, so the scan cannot tell trashed-wallet rows apart (unit tests
  cover it).

Decisions (owner, 2026-12-13): "Giao dịch" on screen; across currencies the owner types
both amounts and the app shows the rate; a category is required for Thu and Chi; no
entry dated after today; "Đã đóng" is the way to retire a wallet. Settled by Claude
(technical): `LedgerEntry` a synced record with its own rev; positive amounts with the direction from the type; the rate and the
balance derived, never stored; a fee is its own Chi entry; the guards and known limits
above.
Settled in review (Claude, 2026-12-13): on a same-currency transfer a `to_amount` not
given follows `amount`; the admin change form sends the amount again when a wallet
changes; `CategoryHasEntries` names the trash (its entries may sit in a trashed wallet);
`ledger_rows` uses `vault.visible_links`; one `FinanceAmountOutOfRange` for wallets and
entries; the canary export probes come from the exporter registry.

## Slice 3 — Monthly report

### What the owner gets
In admin: **Tài chính → Giao dịch → Báo cáo tháng** for any month up to
this one. It shows what came in and went out by category, each wallet's balance at the
start and end of the month, and how the last 12 months compare. The same numbers come
from the API for the UI phase. Nothing is stored: the report is computed from the
ledger every time.

### What the report holds (one month, per currency)
Wallets of different currencies are never added together: each currency that has a
wallet row in the month (below) gets its own block, even with no entry that month, VND first, then by code (converting would need a rate the owner
types every month).
- **Tổng quan**: Thu, Chi and Chênh lệch (Thu − Chi) of the month. Transfers are neither
  Thu nor Chi (the owner's money only moves), so a cross-currency transfer changes no
  total.
- **Chi theo danh mục** and **Thu theo danh mục**: each top category with the sum of
  its own entries and its children's, its share of the month's Chi (or Thu) as a whole
  percent, largest first (ties in Vietnamese order); under it its children, largest
  first, and a line "Chung" for entries filed on the top category itself (shown only
  when there are both). A child's and "Chung"'s share are of the month's whole Chi (or
  Thu), as the top's. A category with no entry that month is left out.
- **Ví**: each wallet in this currency that existed by the month's last day
  (`opened_on` ≤ that day) and is not in the trash, in the wallet-list order: Đầu tháng
  · Thu · Chi · Chuyển vào · Chuyển ra · Cuối tháng. Đầu tháng is the balance at the end
  of the previous month (the opening balance when the wallet started during this month);
  Cuối tháng = Đầu tháng + Thu − Chi + Chuyển vào − Chuyển ra, so the row checks against
  the bank app. A closed wallet shows only when it moved that month or its balance is not
  zero. The block ends with the sum of the column (Tổng).
- **12 tháng gần đây**: Thu, Chi, Chênh lệch of the chosen month and the 11 before it,
  newest first, months without entries showing 0.

Every amount is the visible entries' exact sum (the slice 2 rule: entries of a wallet in
the trash count nowhere), shown grouped by spaces with the currency code ("1 455 000
VND"); a share rounds half up ("33%"; a share under 0.5% reads "< 1%").

### Reads (selectors)
- `monthly_report(*, mode, month: date)` (the month's first day) → `MonthlyReport`, plain
  frozen dataclasses (`CurrencyBlock`, `CategoryLine`, `WalletLine`, `MonthTotals`), no
  model instances; database sums grouped by currency, flow and category (no Python loop
  over entries).
- A month after this one (Asia/Ho_Chi_Minh) or outside 01/1900–12/2100 is refused
  (`InvalidReportMonth`, "Chọn một tháng từ 01/1900 đến tháng này."). Reads only: no
  write, no outbox, nothing to sync.

### API
| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/ledger/report?month=2026-12` | The report (default: this month); 400 for a bad month |

It reads `{month, currencies: [{currency, totals: {income, expense, net}, expense,
income, wallets, wallet_total, months}]}`, amounts as decimal text, shares as the text
shown ("33%", "< 1%"), wallet and category ids with their names. The month goes in the query string
(a date, not a name).

### Admin
- **Báo cáo tháng**: a page of the ledger admin (`ledger/report/`), linked from the
  ledger list ("Báo cáo tháng", top right) and from the wallet list. A month field
  ("Tháng", the browser's month picker, `max` this month, default this month) and "Xem";
  the title "Báo cáo tháng 12/2026". Each currency block as above, in tables; each
  category line links to the ledger filtered on that category, month and the block's currency (filter "Tiền tệ" of the ledger, by the currency of "Ví") ("Chung" stays
  text: the filter of a top category includes its children), each wallet line to the
  ledger filtered on that wallet and month, each month of the 12-month table to that
  month's report (a month before 01/1900 stays text).
- Empty states: a month with no entry: "Tháng này chưa có giao dịch." above the wallet
  table (balances still show); no wallet at all: "Chưa có ví: thêm ví ở Tài chính → Ví
  trước." A refused month shows `InvalidReportMonth`'s text and this month's report.
- Labels: "Tổng quan", "Thu", "Chi", "Chênh lệch", "Chi theo danh mục", "Thu theo danh
  mục", "Danh mục", "Số tiền", "Tỷ lệ", "Chung", "Ví", "Đầu tháng", "Chuyển vào",
  "Chuyển ra", "Cuối tháng", "Tổng", "12 tháng gần đây", "Tháng".

### How the owner uses it (admin)
1. **Tháng này**: Giao dịch → Báo cáo tháng. Block VND: Thu 20 000 000, Chi 4 500 000,
   Chênh lệch 15 500 000. Chi theo danh mục: Ăn uống 1 200 000 (27%), under it Cà phê
   300 000 and Chung 900 000; Nhà ở 3 000 000 (67%)…
2. **Đối chiếu ví**: the Ví table, row Tiền mặt: Đầu tháng 1 500 000, Chi 1 200 000,
   Chuyển vào 2 000 000, Cuối tháng 2 300 000, the same as the wallet list today.
3. **Xem kỹ**: click "Cà phê" → the ledger of Cà phê in 12/2026.
4. **Tháng trước**: pick 11/2026, or click it in the 12-month table.
5. **Có USD**: a second block USD below VND with its own totals; no sum across them.

### Privacy notes
- The report shows without the PIN. The URL carries the month and ids only. Logs: none.
- Canary: probes for the report with this month, a past month, a refused month and no
  month.

### Tests (written first)
Totals per flow and currency (transfers counted in no total); category roll-up with
children, "Chung", shares (rounding, "< 1%"), order and ties; wallet rows (start from
the previous month, a wallet started this month, Cuối tháng equal to today's balance in
this month, a closed wallet shown or hidden, the column sum); 12 months with empty
months; trashed wallets counted nowhere; month bounds and the refusal; the API shape; the admin page, its links, picker and
empty states; the query count stays flat as entries grow; canary.

### Deferred
- Totals converted to one currency, budgets per category, charts (Phase 9 UI dashboard),
  a markdown export of the report, a yearly report: when the owner asks.
- Nits left by review (for the next slice that touches finance): `monthly_report` opens
  `transaction.atomic` (with `IMMEDIATE`, a write lock for a read, which no other read takes);
  `reports.py` calls `selectors._ledger_sum` and `_wallet_sort_key` (make them public,
  input from `ledger_rows` only); a second `"VND"` literal (`admin.py`); the report's
  label tests match substrings; the canary's last-month probe has no data to find and
  its months are computed at import (a run across a month's end could fail); a currency
  whose only wallets are closed at zero and idle that month loses its block, its
  12-month history too.

Decisions (owner, 2026-12-13): totals per currency, never converted; the 12-month table.
Settled by Claude (technical): computed on every view, nothing stored or synced;
transfers in no total; the "Chung" line; the wallet table that checks against the bank;
the browser's month field.
Settled in review (Claude, 2026-12-13): a block per currency with a wallet row (balances
show in an empty month); shares as text;
"Chung" and months before 01/1900 without links; children's shares of the whole month.

## Possible duplicates

### What the owner gets
A list to look through of transactions that may have been entered twice (on both machines the same evening, or today
and again two days later). For each group the owner deletes the extra one, or says "Không trùng" and never sees that
group again. The app never deletes or merges by itself.

### How the owner uses it (admin)
1. **Ghi hai lần**: Tài chính → Giao dịch shows the button "Có thể trùng (1)". The page has one group: 25/12/2026 · Chi ·
   Tiền mặt · Ăn uống · 250 000 VND "Ăn tối", entered 25/12 at 19:40 on the desktop, and the same without a note, entered
   at 22:15 on the laptop. "Xóa" on the second opens the usual delete page; confirmed, the list comes back without the group.
2. **Mua thật hai lần**: coffee, 45 000 VND, each morning from 21/12 to 25/12, is one group of five. "Không trùng" once and it is
   gone. The coffee of 26/12 brings back only what is near it: 26/12 with those of 23, 24 and 25/12.
3. **Phí hằng tháng**, 65 000 VND on the 1st of each month: never listed, the dates are too far apart.
4. **Rút tiền ghi hai kiểu**: Chuyển tiền "Ngân hàng A → Tiền mặt" 2 000 000 and, the same day, a Chi of 2 000 000 from
   Ngân hàng A: one group, since the money left the wallet twice.
5. **Bấm nhầm "Không trùng"**: open one of those transactions, untick "Không trùng", save; the group is back.

### Which ones are listed
- Two transactions are a **pair** when their dates are at most 3 days apart (`NEAR_DAYS`) and the same amount left the same
  wallet in both, or came into the same wallet in both. Chi and the sending side of a transfer are money out; Thu and the
  receiving side are money in. Two transfers are a pair only when both wallets are the same too (1 000 000 to
  Tiết kiệm and 1 000 000 to Tiền mặt are two different moves).
- Category and note are not compared: the second time they are often typed differently. The owner sees both.
- A pair whose two transactions both carry the mark "Không trùng" is not listed. Pairs that share a transaction form one
  **group**, so a habit is one press, not one per day.
- Only visible entries (Slice 2) count: one of a wallet in the trash is neither listed nor counted. A closed wallet's are
  listed: "Không trùng" works on them, deleting gives `WalletClosed`, which says what to do.
- Groups newest first (by their newest transaction), and newest first inside a group (date, then id).

### The mark
- `LedgerEntry.not_duplicate` ("không trùng", default false), help text "Bỏ chọn để app hỏi lại giao dịch này có bị ghi hai lần
  không.". A mark on the transaction, not a record of pairs: one more column that syncs like any other, no new
  kind of record; the sync format stays (a machine with an older app asks to be updated first, as after any migration).
- It answers for the transaction as it was: when its type, a wallet, an amount or the date changes to another value, the mark goes, even if
  the same save sends it. A new note or category keeps it.
- The same mark given on both machines before they synced is one version, not a conflict: its new rev is computed from the rev before it ([sync.md](sync.md) → Slice 1).
- Known limits: after restoring an old backup, an entry marked on both machines and then edited on one can show as a conflict although nothing is missing. Two pairs marked separately on two machines before they synced stay hidden, although the four now lie near each other.
  Choosing per field in a conflict takes the mark together with type, wallet and amounts, not with the date.

### Reads and writes
- `duplicates.duplicate_groups(*, mode)` → groups of `LedgerEntry`, from `selectors.ledger_rows`; computed on every view, nothing stored.
- `services.mark_not_duplicates(entry_ids, *, mode)`: all or none, in one transaction; a missing or hidden id is `LedgerEntryNotFound`; one that
  already has the mark is left as it is; through `save_record`. Allowed in a closed wallet: no balance changes.
- `update_ledger_entry` takes the key `not_duplicate` (true or false; anything else `InvalidLedgerValue`) and applies the rule above.

| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/ledger/duplicates` | `[{entries: […]}]`, each entry as in `/api/ledger` |
| POST | `/api/ledger/not-duplicates` | `{entries: [ids]}` → 204; 404 when one is missing |

An entry in the API gains `not_duplicate`. A client marks with the POST above (it is what makes the same mark on two machines one version) and unticks with PATCH.

### Admin
- **Button** on the ledger list, left of "Báo cáo tháng": "Có thể trùng (3)", the number of groups; "Có thể trùng" when there is none.
- **Page** `ledgerentry/duplicates/`, title "Giao dịch có thể trùng". On top: "Các giao dịch cùng ví, cùng số tiền, cùng là tiền ra
  hoặc cùng là tiền vào, cách nhau không quá 3 ngày. App chỉ liệt kê, không tự xóa hay gộp. Ghi hai lần thì bấm “Xóa” ở dòng thừa. Đúng là
  hai lần khác nhau thì bấm “Không trùng”: nhóm đó không hiện lại nữa."
- **Each group** is a table: Ngày · Loại · Ví · Danh mục · Số tiền · Ghi chú · Nhập lúc · Thao tác ("Sửa", "Xóa"); under it the button "Không trùng". "Nhập
  lúc" ("25/12/2026 19:40", Vietnam time) comes from the id, which holds the moment it was made. A date that another row
  of the group has too reads "25/12/2026 (cùng ngày)".
- "Xóa" is the existing delete page with its check for a newer version; after deleting, this list opens again, not the ledger. When the group
  is no longer the one the list showed (the other row was deleted or changed meanwhile), nothing is deleted and the list opens with the newest version.
- Every delete of a transaction (this page, its own page, several at once, the API) also gives the rows that pair with the deleted one a new version (`services.delete_ledger_entry`): when the desktop deletes one half
  of a pair and the laptop the other before they synced, the sync shows conflicts instead of losing both.
  Two different deletes in one group can also make a conflict on a row they both kept: one click too many is accepted.
  Known limit: in a chain (the same amount on days 1, 3, 5 and 7) gone through from opposite ends on two machines before a sync, the rows in the middle show as conflicts, but a row
  more than 3 days from everything the other machine deleted goes as that delete says, without a conflict of its own.
- "Không trùng" carries a token of the rows shown. When one of them changed or is gone, nothing is marked and the list opens with the newest version.
- At most 50 groups at a time, the newest.
- The change form shows the tick box "Không trùng" only when the mark is set; the add form never.

| Case | Text |
|:-|:-|
| Nothing to show | Không có giao dịch nào có thể trùng. |
| More than 50 groups | Đang hiện 50 nhóm mới nhất trong 63 nhóm. Xử lý xong nhóm nào thì nhóm cũ hơn hiện ra. |
| "Xóa", the group changed | Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, nên chưa xóa gì. Đây là bản mới nhất: xem lại, rồi bấm “Xóa” lần nữa nếu vẫn cần. |
| Marked | Đã ghi là không trùng. Muốn app hỏi lại thì mở một giao dịch trong nhóm và bỏ chọn “Không trùng”. |
| Changed meanwhile | Nhóm này đã thay đổi ở nơi khác (đồng bộ hoặc tab khác) sau khi trang này mở ra, nên chưa ghi gì. Đây là bản mới nhất: xem lại, rồi bấm “Không trùng” lần nữa nếu đúng. |

### Privacy notes
Works the same without the PIN, as all of finance. The address holds ids and fixed words only; logs hold nothing. Export: the mark is not in `ledger.md`.
Canary: probes for the page, the button's count and both endpoints.

### Tests (written first)
The pair rule: 3 and 4 days apart, another wallet, amount or direction, transfer with transfer, transfer with Chi and with Thu, across currencies; groups
that chain; a property test against comparing every pair; the mark hides, a new entry brings back only what is near it, each change that
clears it and each that keeps it; trash and closed wallets; all or none; order; the API; the page with its texts, count, 50 groups, token, the way back
after deleting; the walk-throughs; outbox and a round trip between two machines; canary; migration forward and back.

### Decisions
Owner, 2026-12-25: the mark is remembered, 3 days, transfers count, no warning on saving.
Approach: Actual and Firefly III look for duplicates while importing a bank file and then merge or skip by themselves; everything here is typed by hand,
so a list the owner decides on fits better. Rejected: a record per pair (a new synced kind for the same result), no mark at all (every
habit would stay in the list for good), the same date only (misses what is typed again a day later), a warning on every save (a daily coffee
would warn every day).

## Wallet checks

### What the owner gets
The owner types the balance a wallet really has (the bank app, the cash counted) on a date. The app says whether it agrees
and, when it does not, by how much and which transactions since the last check that agreed may be the reason. Each check is
kept, so the next one only looks at what came after. The app never changes a balance or a transaction by itself.

### How the owner uses it (admin)
1. **Khớp**: Tài chính → Ví → "Đối chiếu" in the row of Ngân hàng A. Ngày is today, 25/12/2026; Số dư thực tế `18300000`. "Khớp." The
   wallet list now reads "Khớp đến 25/12/2026".
2. **Lệch, ghi hai lần**: on 31/12 the bank shows 17 800 000, the app 17 550 000. The page says "Thực tế nhiều hơn app 250 000 VND…", lists what is
   dated 25/12 to 31/12, and above it the Chi of 250 000 "Ăn tối": "Bỏ giao dịch này thì khớp…", with a link "Có thể trùng". The extra one deleted
   there, the check reads "Khớp" when opened again: nothing to type a second time.
3. **Quên ghi**: Tiền mặt has 37 000 less than the app. "Ghi khoản còn thiếu" opens the add form with Tiền mặt, Chi, 37000 and the check's date
   filled in; the owner picks a category ("Khác" when unknown), changes the amount if only part of it is known, and saves. The check opens again: "Khớp".
4. **Ghi ngược chiều**: a refund of 100 000 entered as Chi makes the app 200 000 too low; that transaction is pointed out: "Đổi chiều…".
5. **Nhầm ví**: lunch paid by card, entered under Tiền mặt. Checking Ngân hàng A points it out: "Đang ghi ở ví khác…".
6. **Thẻ tín dụng**: the bank says "dư nợ 2 000 000"; the owner types `-2000000`. Typed without the minus, the page asks whether it was meant.
7. **Sửa giao dịch cũ**: a transaction of 20/12 changed in January: the check of 25/12 now reads "Lệch 50 000 VND (25/12/2026)" in the
   wallet list, until the change is undone or a newer check agrees.

### Model
| Model | Kind | Fields |
|:---|:---|:---|
| `WalletCheck` (Lần đối chiếu) | A synced record with its own `rev`, as a ledger entry | `wallet` (FK `Wallet`, CASCADE), `checked_on` (date), `balance` (big int, minor units, may be negative), `rev` |

- It stores only what the owner saw. Whether it agrees is **computed on every view**, never stored: an edit of an old transaction, a new opening balance or
  what the other machine sends needs no update of a check and cannot leave a wrong "Khớp" behind.
- It is added and deleted, never changed (a typing mistake: delete, type again), so two machines never edit the same one. No unique rule on
  wallet and date: a check on each machine the same day is two true facts. The same figure typed twice is two checks: what each
  one sees depends on when it was typed, so returning the older one could hide a new difference.
- Constraints: the balance range (`AMOUNT_LIMIT_MESSAGE`), the date range 01/01/1900–31/12/2100. A migration that only adds a table; the bundle format stays (a machine with
  an older app asks to be updated first).

### When a check agrees
- The app's balance of a date = opening balance + every visible entry (Slice 2) up to and including that date.
- **The day of the check**: a check typed on its own day (Vietnam time, from the moment in its id) is a figure from the middle of that day, and entries come before and after it. It agrees when its
  balance equals the app's with that day's entries entered before the check, or after any of the ones entered later, in the order they were entered (their ids). A dinner entered in the evening does not
  spoil the check made at noon, and a coffee of the morning entered late still completes it. A check typed on a later day is that day's closing balance: only the end of the day counts.
- Entries of the day after the moment that agreed (the last such moment) are listed under "Khớp.", so an entry made twice there is seen, with its link "Có thể trùng".
- Known limit: when another entry of the same day was entered between the check and the forgotten one, the check stays "Lệch"; the page then asks for a new check instead of offering an amount that is no longer right.
- **Difference** = the balance typed − the app's at the end of that day. When the check agrees it is 0 and the app's balance is the one of the moment that agreed.
- A check dated before the wallet's `opened_on` (moved later since, or by the other machine) cannot be compared: it is listed as such and counts nowhere.
- **The last one that agreed**, for a check: the newest other check before it (`checked_on`, then id) that agrees now. The transactions behind a difference are the
  wallet's own, dated from that check's day (the whole day) to this one's; with no such check, all of them up to this one's day.

### What is pointed out
With *s* what an entry does to this wallet (money in is positive) and *d* the difference, each from the transactions above:
| Rule | Text |
|:---|:---|
| −*s* = *d* | Bỏ giao dịch này thì khớp: có thể ghi thừa, nhầm ví, hoặc ngân hàng chưa tính. |
| −2*s* = *d* | Đổi chiều giao dịch này (Chi thành Thu, hoặc ngược lại) thì khớp. A transfer: Đổi chiều giao dịch này (đổi chỗ hai ví, và hai số tiền nếu khác tiền tệ) thì khớp. |
| an entry of the same dates (never before this wallet's start) that does not touch this wallet, in a wallet of the same currency, with *s* = *d* on one side | Đang ghi ở ví khác: chuyển sang ví này thì khớp. |

The third rule looks at every wallet but this one, each side of a transfer included, and leaves out an entry that names this wallet. At most 20 hints (`HINT_LIMIT`), the newest.
These are hints: several can fit by chance, and none may.

An entry in a group of [possible duplicates](#possible-duplicates) has the link "Có thể trùng" (`ledgerentry/duplicates/?entry=<id>`: that page with this group only; no such group any more: the whole list) in place of "Xóa", here and in the list: its delete is safe when each machine
deletes another half before they synced. Any other entry has "Xóa", the usual delete page. If each machine deletes a different entry that fits, the check reads "Lệch" again after the sync.

### Reads and writes (`checks.py`, services)
- `checks.wallet_checks(wallet_id, *, mode)`: every check with its result, newest first; `checks.latest_results(wallet_ids, *, mode)` for the wallet list and export;
  `checks.check_detail(check_id, *, mode)`: the result, the last one that agreed, the transactions and the hints. All use one function that
  compares, from `selectors.ledger_rows`; the number of queries does not grow with checks, wallets or entries.
- `services.create_wallet_check(wallet_id, *, mode, now, balance, checked_on=None)` (default today) and `services.delete_wallet_check(check_id, *, mode)`, through `insert_record` and `delete_record`.
- A closed wallet can be checked and its checks deleted: no balance changes. A wallet in the trash is 404 and its checks show nowhere. Checks do not stop
  a wallet without entries from being deleted; they go with it.

| Method | Path | Purpose |
|:---|:---|:---|
| GET | `/api/wallets/{id}/checks` | `[{id, checked_on, balance, state, ledger_balance, difference}]`, newest first; `state` is `matched`, `off` or `before_start` (then the last two are null) |
| POST | `/api/wallets/{id}/checks` | `{balance, checked_on}` → 201, as below |
| GET | `/api/wallets/{id}/checks/{check_id}` | The check, `since` (`{id, checked_on}` of the last one that agreed, or null), `entries` (the newest 200, as in `/api/ledger`; when `matched`, those of its day after the moment that agreed), `entry_count` (all of them) and `hints` (`[{entry, reason}]`, `reason` `extra`, `wrong_way` or `other_wallet`). Hints only when `off`; `before_start` has neither |
| DELETE | `/api/wallets/{id}/checks/{check_id}` | 204. A check of another wallet is 404, here as above |

### Admin
- **Wallet list**: a column "Đối chiếu" after "Số dư": "Khớp đến 25/12/2026", "Lệch 50 000 VND (25/12/2026)" (the amount without a sign), or "Đối chiếu" when there is none; always the link to the page.
  It shows the newest check that can be compared. The wallet's change page has the same link.
- **Page** `wallet/<id>/checks/`, title "Đối chiếu ví": the wallet's name and today's balance in the app, the form, the result of the newest check, then "Các lần đối chiếu" (Ngày · Số dư thực tế · Kết quả;
  each opens `wallet/<id>/checks/<check_id>/`, the same page with that check's result). Saving leads to the new check's page; a refused form shows no result, so its delete button never stands beside another check than the one that was open.
- **Form**: Ngày (today) · Số dư thực tế · "Đối chiếu". Help texts: "Ngày bạn xem số dư. Không sau hôm nay."; "Số ngân hàng đang hiện, hoặc tiền mặt đếm được, ví dụ 1500000 (VND), 12.34
  (USD). Thẻ tín dụng hay khoản nợ: số âm, ví dụ -2000000 khi còn nợ 2 triệu. Không dùng dấu ngăn hàng nghìn."
- **Result**: the date, both figures (one when they agree) and the text of the table below; when off, the hints, then the transactions, newest first (Ngày · Loại · Ví · Danh mục · Số tiền · Ghi chú · Nhập lúc · Thao tác), at most 200 with
  a link to the wallet's ledger for the rest (hints look at all). The hints are the same table with the column "Gợi ý" first, so that it shows on a narrow screen too. "Sửa", "Xóa" and "Ghi khoản còn thiếu" come back to this check once saved or deleted.
- **"Ghi khoản còn thiếu"** opens the usual add form: this wallet, Thu when *d* > 0, Chi when *d* < 0, the amount, the check's date. The address carries the check's id, never the amount. Nothing is saved until the owner saves. Not shown for a closed wallet, nor when an entry of the check's own day was entered after it (below).
  Saving that form when the difference is no longer the one it was opened with (a second press, or a sync that brought the missing entry) is refused.
  "Lưu và thêm mới" leads to the form with what is still missing, or to an empty one when the check agrees. When an entry of the check's own day was entered after it (so also after a first part saved from this form today)
  it fills in the wallet, the date and Thu or Chi, and leaves the amount to the owner.
  Known limit: a form opened with the PIN and saved after it ended opens again empty, without the check: nothing is saved.
- **"Xóa lần đối chiếu này"**: a button on the result, at once (two numbers, quick to type again).

| Case | Text |
|:---|:---|
| Agrees | Khớp. |
| Agrees, with later entries of that day | Giao dịch cùng ngày ghi sau lúc khớp (then the list) |
| The add form, the check agrees meanwhile | Lần đối chiếu này đã khớp nên chưa ghi gì: có thể khoản này vừa được ghi hoặc đồng bộ về. Vẫn muốn ghi thì vào Giao dịch → Thêm. |
| The add form, still off but by another amount | Số lệch đã thay đổi sau khi trang này mở ra nên chưa ghi gì: có thể khoản này vừa được ghi hoặc đồng bộ về. Mở lại lần đối chiếu để xem số lệch mới. |
| The add form, the check deleted meanwhile | Lần đối chiếu này đã bị xóa sau khi trang này mở ra nên chưa ghi gì. Vẫn muốn ghi thì vào Giao dịch → Thêm. |
| *d* > 0 | Thực tế nhiều hơn app 250 000 VND: có thể thiếu một khoản thu, hoặc một khoản chi bị ghi thừa. |
| *d* < 0 | Thực tế ít hơn app 37 000 VND: có thể thiếu một khoản chi, hoặc một khoản thu bị ghi thừa. |
| Under both | Dùng hai máy thì đồng bộ cả hai trước: máy kia có thể còn giao dịch chưa gửi. |
| The figure typed is positive and the app's is the same below zero | Số vừa nhập đúng bằng số dư trong app nhưng ngược dấu. Thẻ tín dụng hay khoản nợ thì nhập số âm: xóa lần này rồi nhập lại. |
| Off, typed on its own day, and an entry of that day was entered after it | Có giao dịch cùng ngày được ghi sau lần đối chiếu này nên số lệch có thể không còn đúng. Xem lại số dư thực tế rồi đối chiếu lại. |
| Off, a newer check agrees | Lần đối chiếu ngày 31/12/2026 sau đó đã khớp, nên có thể bỏ qua lần này. |
| List, after one that agreed | Giao dịch từ lần khớp ngày 25/12/2026 đến 31/12/2026 |
| List, none agreed before | Chưa có lần nào khớp trước đó, nên đây là mọi giao dịch của ví đến ngày đó. Số dư đầu là 1 500 000 VND: kiểm tra cả số này. ("Số dư đầu" links to the wallet) |
| More than 200 | Đang hiện 200 giao dịch mới nhất trong 340. ("Xem tất cả" links to the wallet's ledger) |
| More than 20 hints | Đang hiện 20 gợi ý mới nhất. |
| No transaction in between | Không có giao dịch nào trong khoảng này. |
| Before the wallet's start | Ngày này trước ngày bắt đầu của ví nên không so được. |
| Closed wallet, off | Ví đã đóng: bỏ chọn "Đã đóng" ở ví rồi mới ghi, sửa hay xóa giao dịch của ví. (`WalletClosed`) |
| No check yet | Chưa đối chiếu lần nào. |
| Deleted | Đã xóa lần đối chiếu. |
| Balance missing or badly typed (`InvalidWalletAmount`), too large (`FinanceAmountOutOfRange`) | the texts of Slice 1 |
| `InvalidCheckDate` (after today) | Ngày đối chiếu không được sau hôm nay. A date the form cannot read keeps Django's "Nhập một ngày hợp lệ." |
| `CheckBeforeWalletStart` | Ngày đối chiếu không được trước ngày bắt đầu của ví. Chọn ngày sau, hoặc sửa ngày bắt đầu của ví. |
| `WalletCheckNotFound` | Không tìm thấy. |

### Export
`wallets.md` gains "Đối chiếu gần nhất" after "Số dư": "Khớp 2026-12-25" or "Lệch 50000 VND 2026-12-25" with the difference's sign, empty when there is none.

### Sync
Checks travel as credits do. A wallet without entries deleted for good on one machine while the other added a check: a conflict on both, answered as any other; nothing is lost silently.

### Privacy notes
Works the same without the PIN, as all of finance. The address holds ids and fixed words only; logs hold nothing; `WalletCheck.__str__` returns the id. Sync: "Lần đối chiếu" in the label map, its balance
shown as an amount. Canary: probes for both pages, the wallet list's column, the prefilled add form and every endpoint.

### Tests (written first)
Agreement: the moment of the check and any later one of its day, a check typed on a later day, entry order, transfers both ways and across currencies, negative balances, a trashed wallet, `opened_on` itself and before it; a property test
against adding up by hand; an edit, a deletion and a new opening balance change an old result; the last one that agreed, and none; each hint and its near misses; the same figure typed again after a new entry; refusals; closed wallet;
number of queries; the API; the pages with every text, the way back, 200 rows; the walk-throughs; export; outbox, and a round trip between two machines: a check made before the other's
entries arrive, checks on both the same day, the missing entry added on both, a wallet deleted there; canary; migration forward and back.

### Deferred
A reminder to check, a check of several wallets at once, bank statement import: when the owner asks.

### Decisions
Owner, 2026-12-25: checks are remembered; the prefilled "Ghi khoản còn thiếu", which counts in the monthly report as any entry; the hint about another wallet; an old check that stops agreeing
shows in the column only, with no warning on saving.
Approach: Beancount keeps the figure seen as a fact of its own and compares it again on every run; that fits here, where old transactions can change on two machines. Actual and Firefly III have the
owner tick off each transaction against the bank, then lock them or add a correcting transaction by themselves; rejected: hundreds of ticks a month by hand, a new version of every
ticked transaction to sync, and a booking the owner did not make. Rejected too: storing nothing (every difference would list the wallet's whole history again), storing "khớp" as a mark (an old edit
would make it untrue).
