# Plan: bank mails, part 1: the reader

**Goal**: one pure function that turns the raw bytes of a mail into what it says, or says why it cannot. It stores nothing, writes no money and knows no database; the next plan uses it.
**Read first** in `docs/modules/budgets-repeats-mail.md`: Slice 4 → Reading (with its table), and the first line of "Two machines, one mail". Style: `finance/schedule.py` and its tests.

## Code
- `models.py`: only the two `TextChoices` `BankMailKind` (`mb_transfer` "Thư chuyển khoản MB", `mb_card` "Thư thẻ MB", `momo` "Thư MoMo", `unknown` "Không rõ") and `MailProblem` (`none` "Không", `not_read` "Không đọc được", `check_failed` "Không chắc do ngân hàng gửi"). No model, no migration.
- **`finance/bank_mails.py`** (pure, layer of `displays`): `read_mail(raw: bytes, *, minor_units: Mapping[str, int]) -> ReadMail` (the decimals of each currency code, given by the caller; a code not in it: not read).
  - `email.message_from_bytes(policy=default)`; subject compared whole, NFC, without case and extra spaces. `html.parser` turns the `text/html` part into pieces (no such part: not read): text of one block element (td, th, div, p, li, tr, h1–h6, br ends one), spaces and `&nbsp;` as one space, zero-width characters out, script, style and head skipped. `labelled(pieces, label)`: the label exactly once (without case, one ":" at its end allowed), the next piece the value; else not read.
  - Pattern: Registry of `MailReader` by (address, subject): the three of the spec. Whole-text patterns only (`fullmatch`); thousands groups of three; a decimal part of zeros is dropped; more decimals than the currency has, an amount of 0, a date that does not exist: not read. `Tình trạng` must be "Giao dịch thành công". One boundary in `read_mail` catches every `Exception` of the parsers (RecursionError, AttributeError… happen too), gives `not_read` without fields (`check_failed` when it happens at the sender or the subject) and logs the type only: a mail made to break the reader must not stop the ones after it.
  - Sender: exactly one `From` header with exactly one address, one of the three (compared in lower case), else kind unknown. Topmost `Authentication-Results`: written by `mx.google.com`; comments in brackets and quoted text taken out before splitting at ";"; exactly one `dmarc=`, "pass", with one `header.from` equal to the domain of the address. Comments and quotes go out in one scan from the left; an unbalanced one fails. Otherwise `check_failed`; the fields are read all the same, and stay empty when they cannot be (`check_failed` is the one kept).
  - Known subject and unknown sender: waiting, `check_failed`, no fields. Another subject: `other`, with the subject and no other field.
  `ReadMail` (frozen): `kind`, `problem`, `is_other` (another subject), `subject` (≤ 200, only then), `occurred_on`, `amount_text` (plain decimal "45000", "12.34"), `currency_code`, `payee`, `content` (cut at 500), `reference` (≤ 64), `tail` (4 digits or `momo`; "" for MoMo paid from elsewhere), `paid_from` (≤ 100; the text of "Nguồn tiền"), `payee_name` (for a transfer the part of the payee before its last " - <account>", else the payee). Empty texts are "". `payee` ≤ 200.
- `payee_key(payee)`: what two payees are compared by (NFC, without case and extra spaces; accents count); reuse the helper the app has for names.
- `pyproject.toml`: `bank_mails` in the layer of `(displays) | (schedule)`.

## Tests first (`tests/test_bank_mails.py`)
`tests/mail_samples.py` builds raw mails with made-up values (two cells a row; two `div`s; base64 and quoted-printable; UTF-8).
Every value is invented: no real name, account or reference.
1. Each kind, every field; two `div`s and two cells read the same; entities and `&nbsp;`; an MB transfer to a name with " - " in it.
2. Not read, nothing filled in: a label missing or twice, wrong order of day and month, 31/02, `1,23,456`, a positive card amount, 0, VND with decimals, "Tình trạng" otherwise, no HTML, broken MIME and charset. Property test: `read_mail` never raises on any bytes; also a mail nested 2,000 deep, a currency not in the table, a payee of 201 characters, content of 501 (cut, read).
3. Sender: display name with the bank's address, two `From`, two addresses, look-alike domain; no result, "fail", two dmarc, another domain, dmarc=pass inside a comment or quotes, a forged second header below, first header not Google's. Advertising: other.

## Done when
Format, lint, types and import contracts are green in the copy, with `finance/tests/test_bank_mails.py` and `backend/tests/test_owner_text.py`. No ask-first item, no dependency: only `email`, `html.parser`, `re`, `decimal`, `datetime`.
