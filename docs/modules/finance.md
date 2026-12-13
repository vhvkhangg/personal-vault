# Finance (`finance`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Phase 6 builds this module in
slices ([roadmap.md](../roadmap.md) → Phase 6): wallets and categories (1), ledger
entries (2), the monthly report (3).

## Purpose
The owner's money: the wallets it sits in (cash, bank accounts, e-wallets, cards), in
several currencies; what comes in and goes out, by category; and a monthly report. A
ledger (brief §6.2): a wallet's balance is its opening balance plus its posted entries.
Budgets and recurring entries come later (brief §6.2).

## Default sensitivity
PRIVATE, always (brief §4.1: finance is private). The whole module is a PRIVATE-mode
tool: in PUBLIC mode no wallet, category or amount shows, counts, searches or exports,
and every write is refused. A wallet can never be pinned PUBLIC (a pin rule that matches
nothing, as "Chính tôi" in [people.md](people.md)); NSFW changes nothing.

## Slice 1 — Wallets and categories

### What the owner gets
In admin and the API (PRIVATE mode): add wallets with a name, a type, a currency, an
opening balance and the date it counts from; mark a wallet closed; keep a tree of
income and expense categories, seeded with a short Vietnamese list the owner renames,
adds to or deletes from. Wallets are found by search and dedup (PRIVATE mode) and export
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
  needs a date: an empty or null date on a change is refused ("Ngày bắt đầu phải từ
  01/01/1900 đến 31/12/2100."), never turned into today, because slice 2 computes
  balances from it. Negative balances are allowed (a credit card or a loan owes money).
- **Currency** can change while the wallet has no entries (slice 2 adds that guard): the
  opening balance keeps its value ("1500000" VND → "1500000.00" USD; "1500000.00" USD →
  "1500000" VND, trailing zeros fit). It is refused, with a message that asks for the
  opening balance again, only when real decimals would be lost ("12.34" USD → VND).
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
Every write needs PRIVATE mode (`FinanceNeedsPrivateMode`), checked first, before any
id is resolved. Ids resolve through the mode-aware selectors.
- `create_wallet(*, mode, now, names, wallet_type, currency_id, opening_balance,
  opened_on, note)`: at least one name, the first primary (`vault.add_names`); the
  currency through `vault.get_reference`; the amount rules above; through
  `vault.create_entry`.
- `update_wallet(entry_id, *, mode, now, changes)`: only the keys given (`wallet_type`,
  `currency`, `opening_balance`, `opened_on`, `closed`, `note`); an empty change writes
  nothing; currency and opening balance checked together (above); through
  `vault.save_with_stamp`. Names, tags, trash and restore use the vault's shared
  endpoints and services.
- `create_category(*, mode, name, flow, parent_id)`, `update_category(category_id, *,
  mode, changes)` (keys `name`, `parent`: rename and move; the flow never changes),
  `delete_category(category_id, *, mode)`: the tree rules above; the name trimmed, NFC,
  1–50 characters with a letter or digit, unique among siblings
  (`DuplicateCategoryName`); a category with children is not deleted
  (`CategoryInUse`; slice 2 adds "used by an entry"). Writes through `insert_record`,
  `save_record`, `delete_record` (the outbox).

### Reads (selectors)
In PUBLIC mode every list is empty and every id is "not found" (404).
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

Admin (PRIVATE mode, like all admin): wallets through the services with the shared admin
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
- **Danh mục**: the list reads as the tree (each top category followed by its children,
  in Vietnamese order) with a filter Thu/Chi; the parent picker shows "Chi · Ăn uống",
  only top categories of the same flow, and says why it is empty for a category that
  has children. Deleting a category that has children names those children.
- Every message the owner reads is Vietnamese (the module's errors included), and
  admin and API show the same text (one message per rule, in the service).

### Export
`wallets.md` (rows only in an export that includes PRIVATE; the PUBLIC-only file has no
rows, like any module whose entries are all hidden): Tên · Tên khác · Loại · Tiền tệ · Số dư đầu (decimal text with the
currency code) · Ngày bắt đầu · Đã đóng · Tag · Yêu thích · Ghi chú. Categories export
with the ledger (slice 2).

### Privacy notes
- Wallets read through `entry_rows` / `get_entry` (the vault filter, so a wallet is
  never visible in PUBLIC mode); categories through one selector that returns nothing in
  PUBLIC mode: their names are owner data (as tags and platforms the owner adds).
- The PRIVATE-mode-only write check comes before any lookup, so a PUBLIC-mode write
  answers the same whatever the id.
- The reference currencies stay the same in both modes ([vault.md](vault.md) → Slice 8);
  PUBLIC mode shows no count of wallets of any kind (the admin, PRIVATE only, shows no
  filter counts either: `show_facets` off).
- Model `__str__` returns the id (wallets and categories).
- Sync: a received category goes through the tree rules before it is written (a check
  registered in `vault.record_checks`, [sync.md](sync.md) → Slice 4); a refusal is a
  clash in the conflict queue. Two machines that each move one top category under the
  other would otherwise make a loop with no root.
- Canary: wallets of each type with the canary in names and notes, one closed, one
  trashed; an owner-made category and a child named with the canary; probes for every
  endpoint and filter, writes included, with the positive control in PRIVATE mode.

### Tests (written first)
Amount parsing and formatting per minor units (property test: format then parse returns
the same value for 0, 2 and 3 decimals; too many decimals and the bound refused);
currency change keeps the value or is refused; wallets always PRIVATE (override PUBLIC,
NSFW, no override: every combination); PUBLIC-mode writes refused before lookup; list
order and filters; the category tree rules (two levels, same flow, unique among
siblings, no delete with children); seeded categories with fixed ids and `SEED_REV`;
the outbox (`SYNC_TABLE`: `finance.wallet` an entry, `finance.category` a record);
search and dedup in PRIVATE mode only; export; admin through services; canary;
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
  own when the owner needs them, with a sensitivity rule for the rows the owner adds
  ([privacy.md](../privacy.md) → reference lists).

Decisions (owner, 2026-12-13): app label `finance`; the whole module PRIVATE-mode only
(a wallet never PUBLIC, categories never shown in PUBLIC mode, PUBLIC-mode writes
refused); no owner-added currencies in Phase 6; categories two levels with a fixed flow
and the seeded list above; the seven wallet types above; "Đã đóng" on wallets;
`wallets.md` has rows only in an export that includes PRIVATE.
Settled in review (Claude, 2026-12-13, under the owner's rules of that day: technical
choices are Claude's, the owner's experience is part of done): trailing zeros fit on a
currency change; Vietnamese messages for this module; the admin walk-through above; the
sync tree check; a date is required when a wallet's date is changed (round 2).
