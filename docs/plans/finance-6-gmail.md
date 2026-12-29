# Plan: bank mails, part 4: reading from Gmail

**Goal**: everything behind the page that connects Gmail: the adapter, the key store, signing in, reading after every automatic sync. Needs `finance-5`; the pages come in `finance-7`, so after this plan nothing is connected yet and nothing changes for the owner.
**Read first** in `docs/modules/budgets-repeats-mail.md`, Slice 4: Reading (first point), Connecting to Gmail: the rules, When something is wrong, How it talks to Google. Model: `sync/adapters.py` (key store), `feed/adapters.py` (HTTP), `sync/hooks.py`, `sync/timer.py`.
**Known**: the raw mails were looked at on 2026-12-29: one `Authentication-Results`, `mx.google.com; dkim=pass …; spf=pass (google.com: domain of … designates … as permitted sender) …; dmarc=pass (p=NONE sp=NONE dis=NONE) header.from=<domain>`; MoMo has a second `dkim=fail` before the pass and a `text/plain` part. The reader takes it: make this header the default of `tests/mail_samples.py`.

## Code
- **`finance/adapters.py`**, `Protocol`s with the real ones on `urllib` and `keyring`:
  - `MailBox`: `address()`, `ids_since(day)` (every page, turned round: oldest first), `newest(20)` (the same query without `after`, one page), `raw(id) -> RawMail`. Query `{from:a from:b from:c} after:<epoch seconds of 00:00 Vietnam time>`, `includeSpamTrash=true`. `raw` is base64url; `sent_at` is `internalDate` (milliseconds as text → UTC, whole milliseconds), never the `Date` header. A mail over 25 MB: asked once more with `format=minimal` for its `internalDate`, handed on with empty data.
  - `GoogleSignIn`: `address_for(client, state, challenge, redirect)`, `exchange(client, code, verifier, redirect)`, `refresh(client, token)`; `GmailKeys`: get, set, delete (what is not there: no error). The client values are always passed in.
  - Fixed https hosts as module constants (tests replace them with a local server; never a setting), no redirect followed, 20 s, a `User-Agent` without anything personal; the access token only in memory and in the `Authorization` header.
  - One entry, `SYNC_KEY_SERVICE` + "-gmail": client values, refresh token, address; at most 2,560 bytes as UTF-16, else finance's own `GmailKeyError`.
- **Errors by kind** (Google gives a reason as `error.errors[].reason` or `error.details[].reason`, OAuth as `error`): `KeyRefused` (`invalid_grant`, 401 after one refresh, 403 `insufficientPermissions`), `ClientGone` (`invalid_client`, `deleted_client`, `unauthorized_client`), `ApiOff` (403 `accessNotConfigured`, `SERVICE_DISABLED`), `NotFound` (a mail gone meanwhile), `NoAnswer` (network, 5xx, 429, 403 for a quota, broken JSON or base64, any other 4xx). Logged: the kind, the status and Google's reason only when it is one of a fixed list.
- **`bank_mails.read_mail`**: empty data gives what a mail over 5 MB gives, never "Thư khác".
- **`MailReading`** (one row, never synced, `finance.mailreading` in `NOT_SYNCED` of `vault/dependents.py` and in the outbox test): `read_from`, `complete_at`, `last_ok_at`, `failing_since`, `connected_at`, `problem`. A migration that only adds.
- **`services/mail_box.py`**
  - `mailbox_of(address)`: SHA-256 hex of the address, stripped, lower case; the only place. `is_right_mailbox(address)`: the rule of the spec, used by sign-in and before every reading.
  - `start_sign_in(session key, redirect, client | None)`, `finish_sign_in(session key, query, now)`: one attempt in memory: PKCE S256, `state` (32 random bytes, compared in constant time, for this session, once, 10 minutes), a newly chosen client waits in it. Address: `response_type=code`, scope only `gmail.readonly`, `access_type=offline`, `prompt=consent`. Kept only as the spec says (refresh token, scope, mailbox); `ApiOff` or `NoAnswer` while asking for the address: kept.
  - `start_reading(day, now)`: stores the day, empties `complete_at`, reads. `read_new_mails(now)`: a lock that does not wait; the window, limits, passed-over mails and what each run writes as in the spec; hands mails to `take_mails` in tens. No request to Google inside a database transaction. Before each ten: does the entry still hold the same refresh token; if not, the run ends quietly.
  - `preview(now)`: `newest(20)` through `read_mail`, nothing saved, also while a run is going. `disconnect()`: as in the spec, ends an attempt too; twice is fine. `connection_state(now)`: what page, home and API show.
- **`apps.py`**: `sync.hooks.register("bank_mail", after_sync=…, notes=…)`; `notes` returns no line; without a connection it does nothing.
- **`backend/conftest.py`**: an autouse fixture that replaces the three adapters, as for the feeds. **`scripts/try.cmd`** also deletes `PersonalVault-try-gmail` and its second name (as the two lines there), with its test.

## Tests first
Fakes for the protocols, and a local HTTP server for the real adapter.
- Window: an earlier day after a complete run reads the older mails; `complete_at` in the future; connected again after two months; today chosen and a second run; a mail of 00:30 on the first day; the 201st mail is older than a week and still comes; a first read of 12 months; a run cut in the middle.
- Mailbox: a wrong one that has only "Thư khác", then the right one; a wrong one beside payments; a machine that only got mails by sync; two fingerprints after a sync.
- One mail: gone; too large (through `take_mails`: it waits); 500 on one: the ones after it come, it is tried again, the run counts as failed; 500 on two in a row ends the run.
- Sign-in: wrong, used, old and another session's `state`; `error=access_denied`; no refresh token; scope missing; API off while asking for the address, then turned on; a refused `code` or another mailbox leaves the key in use as it was; another client.
- Each error kind from both forms of Google's answer, quota 403 against API off, a redirect to another host, an entry over 2,560 bytes, key store refused; the next run works.
- State: 3 days of failing; a machine off for a week shows nothing; restored without `read_from`; restored without a key while the row holds an old problem.
- Two runs at once; disconnected during a run; "Xem thử" writes nothing; the timer goes on when reading fails, and reads when the sync failed.
- **Code, verifier, token and client values stand nowhere** but in the key store, memory and the calls to Google: canary values searched in logs, database, bundle and backup.

## Done when
The gate is green. **Approved ask-first items**: `gmail.readonly` through the owner's own client (owner, 2026-12-27), a migration that only adds. No dependency.
