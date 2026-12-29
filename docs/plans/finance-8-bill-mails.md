# Plan: bank mails, part 6: a bill paid in the MB app

**Goal**: "Xem thử" with the owner's Gmail read every mail but one: a paid bill. It comes with the sender and subject of a transfer but has no "Người thụ hưởng". It must be read.
**Read first** in `docs/modules/budgets-repeats-mail.md`, Slice 4 → Reading: the table and the point "A bill paid in the MB app".

## The mail, as its cells stand (label, value; made-up values)
Ngày, giờ giao dịch `22-12-2026 09:15:00` · Loại giao dịch `Thanh toán hóa đơn` · Số tham chiếu `26356000000000001` · Tài khoản trích nợ `TK THANH TOAN THU - 0000996789 (VND)` · Mã khách hàng `0000111122` · Số tiền giao dịch `(VND) 150,000.00` · Nội dung chuyển tiền `THANH TOAN HOA DON` · Cách thức lệnh `Thanh toán ngay` · Ngày nhập lệnh `22-12-2026` · Thời gian `22-12-2026 09:15:00` · Tình trạng `Giao dịch thành công`

## Code: only `backend/apps/finance/bank_mails.py`
- `_MbTransferReader.parse` takes the payee from a small helper: "Người thụ hưởng" stands anywhere in the mail (also twice, empty or broken) → exactly as today. It does not, and "Loại giao dịch" is "Thanh toán hóa đơn" (`_label_key`) → `payee = "Thanh toán hóa đơn - <code>"`, `<code>` from "Mã khách hàng" by `_required_value`. Everything else → not read.
  That payee has the form of a transfer's (`_MB_TRANSFER_PAYEE`), so `payee_name`, `payee_key`, what the app learns, the note and the conflict names need no change; its check also refuses a code of several words or without a digit.
- Content of a bill: `Mã khách hàng <code>`, then ` · <content>` when the mail's own content, without accents and case, is not "thanh toan hoa don" and not empty. Cut at `CONTENT_MAX_LENGTH` as today.
- `_LABELS` gains "Loại giao dịch" and "Mã khách hàng", so that an empty value is never replaced by the label after it.
- No other file of the app changes; no migration.

## Tests first (`test_bank_mails.py`, a builder `mb_bill_mail` in `mail_samples.py` with all 11 rows above)
- every field of the bill, in both layouts and every encoding; `payee_name` "Thanh toán hóa đơn"; `mail_note` "Thanh toán hóa đơn · Mã khách hàng 0000111122"
- a content that says more is kept after the code; one that repeats the type in other case or with accents is not
- two codes give two `payee_key`s
- not read: the code missing, empty, twice, of two words, without a digit; "Loại giao dịch" missing, twice, or another type ("Chuyển tiền nhanh") without a payee; a status that is no success; a bill that also has an empty or a doubled "Người thụ hưởng"
- a transfer with "Loại giao dịch" "Chuyển tiền nhanh 24/7" and a payee is read as today; a bill type **with** a good "Người thụ hưởng" is read as a transfer
- a bill with a failed DMARC keeps `CHECK_FAILED`, as a transfer does
- in `test_mails_http.py` or beside the services' tests: a bill waits with its note; after "Lần sau tự ghi" the next bill of the same code is entered by itself, one of another code waits

## Done when
The gate is green, and the owner's "Xem thử" in the try run shows that mail as "Đọc được".
**Approved ask-first items**: none needed.
