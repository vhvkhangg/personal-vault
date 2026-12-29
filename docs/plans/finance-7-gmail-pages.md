# Plan: bank mails, part 5: connecting on the page

**Goal**: the owner connects Gmail once on "Thư ngân hàng", tries it, chooses a day; the home page and the page say when something is wrong. The services of `services/mail_box.py` do all the work.
**Read first** in `docs/modules/budgets-repeats-mail.md`, Slice 4: Connecting, Connecting to Gmail: the rules, When something is wrong, How it talks to Google.

## Code
- **`admin/mail_box.py`** on top of "Thư ngân hàng" (`ledgerentry/mail/`), thin: the steps, file (at most 64 KB; JSON with `installed`, both values present, else "Wrong file"; read in memory, never stored as a file), "Kết nối với Gmail" (POST, then Google in the same tab), "Kết nối lại" (no file), "Chọn file khác", "Xem thử", "Đọc thư từ ngày" with "Bắt đầu đọc", "Đọc thư ngay", "Ngắt kết nối". Which of them shows, with every text: the table and the messages in the spec under Connecting, from `connection_state`. Everything only on POST but the page and the way back; the rights are those of the page plus `finance.change_ledgerentry` for all that acts.
- `GET ledgerentry/mail/` on `localhost` redirects to the same page on `127.0.0.1`, before a file is chosen.
- **The way back** is the root `/` (`config/urls.py` includes a small url module of finance; today the root is a 404). GET only, HEAD exchanges nothing. Without `state`: a redirect to the admin's start page, its query dropped. With it: **outside `admin_view`**, whose redirect to the login page would carry `code` and `state` in `next`; it looks at login and permission itself, and without them exchanges nothing; the redirect address handed to Google is built from the port of the request, always `http://127.0.0.1:<port>/`; the clean address is `ledgerentry/mail/`; `Referrer-Policy: no-referrer`, `no-store`; any exception too ends with a redirect to the clean address, and only its type is logged.
- A logging filter cuts the query of the way back from the lines of the development server, in the message and its `args`.
- `POST /api/bank-mail/read` (its path before the one with `{id}`): 200 `{entered, waiting, more}`; 409 while another run is going (`MailReadBusy` needs its own mapping: `config/api.py` answers 400 for every `VaultError`); 400 with the text of the spec for the rest, "Chưa kết nối với Gmail." included. `GET /api/bank-mail` gains `connection: {connected, reading_from, last_ok_at, problem}`, without the address.
- `docs/` stays as it is: the guide is written after the review.
- Home box: the first four texts of "When something is wrong", as the spec says.
- Three small gaps left in `services/mail_box.py` (review of 2026-12-29), each with its test: `finish_sign_in` reads `_disconnect_generation` **before** it takes the attempt; the last "still holds the token" of a run and `_record_success` stand together under `_key_lock`; "App chưa đọc được thư từ …" skips a `last_ok_at` or `connected_at` later than `now`. `GmailKeys.delete` goes with its tests when no page needs it.
- Never call `disconnect` or `finish_sign_in` inside `transaction.atomic()` (the order is key lock, then database).
- The new pages and endpoints in the canary's lists (`test_admin_canary.py`, the endpoint probes) and in `test_api.py`.

## Tests first
Every state of the page with its buttons and texts; wrong file, "web" file, 65 KB; the way back logged out, without the right, with `error=access_denied`, with an exception; `localhost`; a day in the future and one 13 months back; mails left; read-only staff see the state and no button; the home box in each case; the API answers above. Canary values of code, verifier, token and client values are searched in every page, our addresses and the log lines of a callback that fails. The Gmail address is on this page only.

## Done when
The gate is green; tried in the app at 1400 px and on a narrow window; the guide (`docs/owner-guide.md`) and `docs/tong-quan.html` say how; and tried with the owner's Gmail in the try run: connect, "Xem thử" reads the 20 newest right (it saves nothing), "Ngắt kết nối". A first real read waits for real use (owner's rule: no real data before the whole project is done); it is proven with fakes and a local server.
**Approved ask-first items**: `gmail.readonly` through the owner's own client (owner, 2026-12-27). No migration, no dependency.
