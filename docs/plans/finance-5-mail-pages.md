# Plan: bank mails, part 3: the pages

**Goal**: the owner settles the waiting mails in "Cần xem lại", sees where a transaction came from, and finds skipped mails and other mails in "Thư ngân hàng". Needs `finance-4`.
**Read first** in `docs/modules/budgets-repeats-mail.md`: walk-throughs 9–14; Slice 4 → Section "Từ thư ngân hàng" with its table, A transaction that came from a mail, the API line. Model: `admin/review.py`, `admin/ledger.py` ("Sửa rồi ghi" of a repeat), `templates/finance/ledger_review.html`.

## Code
- **`admin/mails.py`**, a mixin of `LedgerEntryAdmin` (the page itself stays in `review.py`, which shows both sections; an empty section is not shown; "Không có khoản nào cần xem lại." only when both are empty). Own POST addresses, each back to the page:
  - `review/mails/`: fields `pick`, `state`, `amount`, `target` (`c:<id>` or `w:<id>`), `wallet` (only where the row has a list), `remember`, each with `_<mail id>`. Only picked rows are read. Each row in its own savepoint; the refused ones are shown again with what was typed, the tick and the reason; messages as in the spec; budget notices once per category. No row picked: "Chọn “Ghi” ở các dòng muốn ghi trước." A box that is not ticked is not sent: no `remember` means no. Another field missing or any doubled: that row is refused as changed meanwhile. A row with a list of wallets has no amount box.
  - `review/mails/<uuid>/skip/`; `review/mails/tail/` (the tail and a wallet; the answer is added to that wallet's numbers).
  - `ledger-review.js`: a choice in "Ghi là" sets the row's tick. The page works without it.
  - "Sửa rồi ghi" → `ledgerentry/add/?mail=<id>&state=<token>`: prefilled with what is known, a box "Lần sau tự ghi" (hidden when `check_failed`), saved through `enter_mail`; a stale one as for repeats. `_is_repeat_add_request` takes any address with `state` today: the two are told apart by `mail` and `repeat`, both at once or neither beside `state` is refused, and nothing falls through to an ordinary add. One helper for the two kinds of prefilled add, not a second copy of the code.
  - "Mở thư": `https://mail.google.com/mail/#all/<message id>`, new tab, `rel="noopener noreferrer"` (tried in the owner's Gmail on 2026-12-29: it opens the right conversation, two mails in one included). Its help text: "Không thấy thư? Tìm trong Gmail theo ngày và nơi nhận."
- **Ledger**: change page "Nguồn: thư MB ngày 25/12/2026" (read only) and "Lần sau tự ghi" for an entry with a mail; the filter needs nothing (it lists `LedgerSource`); the button and the home box count repeats and mails together.
- **Wallet**: `mail_tails` in the form with its help text; list and "Đối chiếu" show "3 thư của ví này đang chờ xem lại." with a link.
- **`ledgerentry/mail/`** "Thư ngân hàng" (button in the ledger): the mails of the last 90 days without a transaction and skipped, with "Đưa lại" (then back to "Cần xem lại"); "Thư khác", the newest 50, day and subject. Empty: "Chưa có thư nào." `finance-6` puts the connection above.
- **API** (`api.py`, `schemas.py`): `GET /api/bank-mail` (waiting rows, skipped, other), `POST /api/bank-mail/{id}` `{action: record|skip|reopen, state, wallet, category, to_wallet, amount, occurred_on, note, remember}`; refusals 400 with the service's text, unknown id 404.

## Tests first
Every walk-through 9–14 through the pages with `take_mails`; each reason with its text; one row ticked beside two filled in: only one entered; three rows of one new shop ticked together: all three; a bad amount in one of three rows; the same page sent twice; a row settled elsewhere meanwhile; 101 rows; two cards with one number; tail typed wrong, tail of a closed wallet; a post as a browser without scripts sends it (no tick, no field); the tick starts on for card and MoMo, off for a transfer and for a MoMo "Chuyển tiền", off with the last choice when there was no tick; "Sửa rồi ghi" of a mail that was not read; a subject and a payee with `<script>`; view-only account; GET writes nothing; no title in an address. API shape, codes, the same in both modes. Canary: both pages, the box, each endpoint, the add form with a missing id. Repeats keep working: their tests stay as they are.

## Done when
As in `finance-4`, with the full canary tests of the pages added. No ask-first item, no migration.
