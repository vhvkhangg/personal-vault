# Plan 6.3 — Monthly report

Spec: [modules/finance.md → Slice 3](../modules/finance.md). Every rule, label, text and
walk-through is there; copy the texts exactly.

## Goal
The owner opens Tài chính → Giao dịch → Báo cáo tháng, picks a month and sees, per
currency, Thu/Chi/Chênh lệch, the category breakdown, each wallet's month and the last
12 months; the API returns the same numbers.

## Approved ask-first items (owner, 2026-12-13)
None needed: no model, migration, dependency, privacy-rule or sync change. If the work
seems to need one, stop and report.

## Settled with this plan
- New module `apps/finance/reports.py` (selectors only: pure reads, Pattern: none).
  `selectors.py` is near 300 lines; the report reads through `ledger_rows` and
  `wallet_rows` from it, never `LedgerEntry.objects` directly.
- Dataclasses (frozen, `slots=True`): `MonthTotals(month: date, income: int, expense:
  int, net: int)`; `CategoryLine(category_id: UUID | None, name: str, amount: int,
  share: str, children: tuple[CategoryLine, ...])` (`category_id=None`, name "Chung" for
  the top category's own entries); `WalletLine(wallet_id, name, start, income, expense,
  transfer_in, transfer_out, end)`; `CurrencyBlock(code, minor_units, totals:
  MonthTotals, expense: tuple[CategoryLine, ...], income: tuple[CategoryLine, ...],
  wallets: tuple[WalletLine, ...], wallet_total: WalletLine, months:
  tuple[MonthTotals, ...])`; `MonthlyReport(month: date, currencies: tuple[CurrencyBlock,
  ...])`. Amounts stay minor-unit ints; schemas and the template format them.
- Queries (constant count, whatever the number of entries): (1) entry sums of the 12
  months grouped by wallet currency, month (`TruncMonth("occurred_on")`) and flow, Thu
  and Chi only; (2) the month's sums grouped by currency, flow and category id; (3) per
  wallet: sums before the month and inside it by flow and side (transfer `amount` out by
  `wallet`, `to_amount` in by `to_wallet`), as conditional `Sum(…, filter=Q(…))`
  subquery annotations on `wallet_rows` like the slice 2 balance; (4) the categories
  (`category_rows`) to name and nest lines.
- Share: `share_text(part, whole) -> str` in `reports.py`: `Fraction` × 100 rounded half
  up, `"< 1%"` when the exact share is > 0 and < 0.5, else `f"{n}%"`.
- Order: currency blocks VND first then by code; category lines by amount desc then
  `vietnamese_sort_key(name)`; "Chung" sorts with its siblings by amount; wallets in
  `list_wallets` order (open first, type, then name).
- Month input: `parse_report_month(text: str | None, *, today: date) -> date` (first
  day); `None` or `""` → this month; format `YYYY-MM`; outside 1900-01…this month →
  `InvalidReportMonth` (a `VaultError`, 400). Today is `timezone.localdate(clock.now())`.
- API: `GET /api/ledger/report` on `ledger_router`, declared **before**
  `/{entry_id}`; a test proves `/api/ledger/report` does not reach the detail route.
- Admin: `LedgerEntryAdmin.get_urls` adds `report/` named `finance_ledger_report`
  (`admin_view`, GET only); template `finance/ledger_report.html` extending
  `admin/base_site.html`; `change_list_template` `finance/ledger_change_list.html`
  adds the "Báo cáo tháng" object-tool link (as `people/account_change_list.html`); the
  wallet list gets the same link the same way. Ledger links use the existing filters:
  `?category=<id>&occurred_on__year=Y&occurred_on__month=M`,
  `?wallet=<id>&occurred_on__year=Y&occurred_on__month=M`.

## Files and functions
1. `finance/reports.py`: the dataclasses, `monthly_report(*, mode, month)`,
   `parse_report_month`, `share_text`, `InvalidReportMonth`.
2. `finance/schemas.py`: `ReportOut` and nested schemas (amounts as decimal text through
   `format_amount`, `share` as given). `finance/api.py`: the route.
3. `finance/admin.py` + `finance/templates/finance/ledger_report.html`,
   `ledger_change_list.html`, `wallet_change_list.html`.
4. `tests/canary/probes.py`: the four report probes; `tests/test_api.py` OpenAPI.
5. `backend/tests/test_architecture.py` if the new module needs a layer entry.

## Tests first (one line per rule)
- totals: Thu, Chi, net per currency; a transfer (same and across currencies) in no
  total; two currencies → two blocks, VND first.
- categories: a child's entries roll up into its top; "Chung" only when the top has both
  own entries and children; a category without entries that month is absent; order by
  amount then name; Thu and Chi separate.
- `share_text`: 1/3 → "33%", 2/3 → "67%", 1/200 → "1%" (half up), 1/1000 → "< 1%",
  0 whole → no division error (no lines anyway).
- wallets: Đầu tháng from earlier months; a wallet started this month starts at its
  opening balance; a wallet started next month absent; Cuối tháng = Đầu tháng + Thu −
  Chi + in − out and, for this month, equals `get_wallet(...).balance`; a closed wallet
  with no movement and a zero balance absent, with a balance present; the Tổng row.
- 12 months: chosen month and 11 before, newest first, empty months 0, crossing a
  year boundary.
- trashed wallet: its entries in no total, line or month; restore brings them back.
- month: `None` → this month (Asia/Ho_Chi_Minh, `NOW` already the 13th); "2026-13",
  "abc", next month, "1899-12" → `InvalidReportMonth` with the spec text.
- PUBLIC mode: empty report, the same with and without data; API 200 with no blocks.
- API: shape and decimal text; 400 for a bad month; `/api/ledger/report` is not the
  detail route.
- admin: walk-throughs 1–5 (numbers, labels, links to the filtered ledger and to other
  months, the month field's `max`), the two empty states, the refused-month message,
  the object-tool links on the ledger and wallet lists.
- performance: `django_assert_max_num_queries` the same for 3 and 30 entries.
- canary: the four probes; the PRIVATE-mode positive control sees the canary names.

## Risks
- `TruncMonth` on SQLite returns a `date` only with `output_field=DateField()`; check
  it in the test of the 12 months.
- Category names come from `category_rows` (PRIVATE only); never read `Category`
  directly in the admin template context.

## What the owner can use
Tài chính → Giao dịch → Báo cáo tháng: the month at a glance, per currency, with links
into the ledger.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md` (Báo cáo tháng) when closing.
