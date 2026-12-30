# Users (`users`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Privacy design (PIN, privacy mode,
admin gating) is in [privacy.md](../privacy.md); this spec covers what `users` builds.

## Purpose
Let the single owner sign in to their own vault on each machine, and keep the rest of
the house out: a password login with a failed-attempt limit (slice 1), then the 6-digit
PIN that switches the display to PRIVATE mode (slice 2).
Its tables are **machine-local** and never synced (each machine has its own login and PIN).

## Slice 1 — Login

### What the owner gets
- **Exactly one account** per machine (owner decision 2026-11-25), created once with
  `createsuperuser` (owner guide → 1). The database refuses a second account; admin
  hides "add user" and "delete user" and shows the active/staff/superuser flags
  read-only, so the owner cannot lock themself out by accident.
- Sign in at `http://127.0.0.1:8765/admin/` with username and password (Django admin
  login page, the only UI until Phase 9).
- After **5 failed attempts in a row** (any username typed), login is locked for
  **15 minutes**; the login page shows the generic "wrong username or password" message
  (it never says whether the username exists or is locked).
- A JSON login API for the future React UI: log in, log out, "who am I".

### Models
| Model | Inherits | New fields | Notes |
|:---|:---|:---|:---|
| `User` | `AbstractUser` (exists) | `is_owner` bool, default true, not editable; `failed_logins` small int ≥ 0, default 0; `locked_until` datetime, null | UUIDv7 pk (ADR-0002). Constraints: `is_owner` is true and unique → at most one row. Machine-local, never synced |

The lock state lives on the single account row: with one account there is nothing else
to count against, so no separate throttle table is needed.

### Use cases (services)
- `check_not_locked(*, now)`: raise `LoginLocked` if `locked_until > now`.
- `record_failed_login(*, now)`: add one to `failed_logins`; at 5, set
  `locked_until = now + 15 min` and reset the count. Does nothing while locked.
- `record_successful_login(*, now)`: reset `failed_logins` and `locked_until`; raise
  `LoginLocked` if login got locked meanwhile.

Both record functions re-check the lock inside one transaction (`BEGIN IMMEDIATE`, set
in settings), so an attempt still checking its password when the lock lands can neither
log in nor restart the count. Each is a no-op when no account exists yet. Time comes
from the clock adapter in `shared`, so tests can move time.

Creating the account and changing its password stay with Django (`createsuperuser`,
admin "change password"); these tables are not synced, so the sync-outbox rule does not
apply to them.

### How login goes through the limit (Adapter pattern)
A custom authentication backend `apps.users.auth.ThrottledModelBackend` wraps Django's
`ModelBackend`: it calls `check_not_locked`, then the normal password check, then
`record_failed_login` or `record_successful_login`. Because Django admin and the API
both call `authenticate()`, both are limited in one place. While locked, even the right
password fails until the lock ends.

### API (django-ninja, router `/api/auth/`)
| Method | Path | Auth | Purpose |
|:---|:---|:---|:---|
| GET | `/api/auth/csrf` | none | Sets the CSRF cookie the UI needs before logging in |
| POST | `/api/auth/login` | none, CSRF required | Body `{username, password}`. 200 with `{id, username}`; 401 on wrong credentials **or** lock (same body, so a lock is not revealed); 422 on malformed body |
| POST | `/api/auth/logout` | session | Ends the session (also ends PRIVATE mode). 204 |
| GET | `/api/auth/me` | session | `{id, username}` |

`id` is the user UUID. Usernames are not PRIVATE vault data, but they are still never
logged.

### Settings
- Passwords: Argon2 (already set). Validators: Django's four, with minimum length **12**.
- Session: login lasts **14 days** (Django default) and survives closing the browser;
  PRIVATE mode is separate and much shorter (slice 2). Cookies `HttpOnly`,
  `SameSite=Lax`, CSRF on.
- `AUTHENTICATION_BACKENDS = ["apps.users.auth.ThrottledModelBackend"]`.

### Logging
`users.login` logs "login failed" / "login locked" / "login ok" with the user id when
known, never the username or password.

### Tests (written first)
- A second account cannot be created (database constraint); admin offers no add/delete.
- Fifth wrong attempt locks login; a sixth attempt with the **right** password still
  fails; after 15 minutes (moved clock) the right password works and the count is reset.
- Wrong usernames count too; success resets the count.
- Admin login page and API login both go through the limit.
- API: wrong password and locked login return the same 401 body; login without CSRF
  token is rejected; logout ends the session; `/me` needs login.
- Anonymous-operations test updated to allow only `health`, `auth/csrf`, `auth/login`.
- Migration forward/backward.

### Out of scope (later slices)
PIN, privacy mode, admin gating and `Cache-Control: no-store` (slice 2); password change
UI (Django admin already has one); two-factor login (not needed for a local-only app).

---

## Slice 2 — Privacy mode

The rules are fixed in [privacy.md](../privacy.md) (mode of a request, Django admin,
browser-side rules). This section is how `users` builds them.

### What the owner gets
- Set the first **6-digit PIN** on a small page that asks for the account password.
  Changing it later needs PRIVATE mode (the current PIN) plus the password, so someone
  at a logged-in screen cannot replace it (owner decision 2026-11-25). A forgotten PIN
  is cleared by the owner in a terminal with `manage.py reset_pin` (owner guide → 7).
- After login the app is in **PUBLIC** mode and the admin just works, without NSFW entries
  (owner, 2026-12-23). **Mở NSFW** in the admin header asks for the PIN (or leads to setting the
  first one); the right PIN switches to **PRIVATE** and goes back to the page the owner came from.
- PRIVATE ends when the owner presses **Đóng NSFW** (admin header), after
  **10 minutes** without a click or keypress, when the app restarts, and on logout or a
  new login. Only while it is open: an idle tab moves to the PIN page after 10 minutes (also after
  sleep or when restored with Back), and every tab asks the server every 15 seconds and
  when it is shown again, so Đóng NSFW in one tab clears the others. A normal page is never taken away.
- Changing the PIN closes PRIVATE, so the next opening asks for the new PIN.
- The login account's password changes only with the old one (Django's `password_change` page); wrong
  old passwords count in the login limit.
- After **5 wrong PINs in a row**, the PIN is locked for **15 minutes** (login is not
  affected).

### Data
| Where | Fields | Notes |
|:---|:---|:---|
| `User` (new fields) | `pin_hash` text, blank; `failed_pins` small int; `pin_locked_until` datetime, null | Argon2 hash via Django's `make_password`. Machine-local |
| Session | `privacy_unlocked_at`, `privacy_last_action` (ISO UTC timestamps), `privacy_process` (random id of the app process that unlocked) | Nothing else; no profiles or epochs |

`PrivacyMode` (`PUBLIC`, `PRIVATE`) lives in `shared/privacy.py`, so `vault` and every
module can use it without importing `users`.

### How the mode is decided (one function)
`users.selectors.privacy_mode(session, *, now)` returns PRIVATE only if all hold:
the keys are present and parse; `privacy_process` is this process's id (compared in
constant time); `unlocked_at` ≤ `last_action` ≤ now; `now - last_action` is under 10 minutes. Anything else → PUBLIC.

A middleware (`PrivacyModeMiddleware`) runs it once per request and:
- lets the path decide for the API (2026-12-23; table in [privacy.md](../privacy.md) → Mode of a request): `/api/nsfw/…` runs only with the PIN
  open, the rest of `/api/…` is always PUBLIC, every other page follows the session. The status API, unlock and lock speak of the session;
- stores the result on the request; code reads it through `shared.privacy.request_mode`,
  which returns PUBLIC if the middleware did not run (unknown → PUBLIC);
- clears the keys when the mode is not PRIVATE (expired or from an old process);
- treats a request without a logged-in user as PUBLIC;
- refreshes `last_action` while the PIN is open, whatever the path, unless the request is **passive**: header
  `X-PV-Passive: 1` (polling such as sync status or job progress), the status API, or
  a GET of the PIN page (where idle tabs go, so they cannot keep each other alive), or
  a path that matches no page (the browser's own `/favicon.ico` request), or anything the browser loads as an image
  (`Sec-Fetch-Dest: image`: the site of a news picture may redirect it to a page of the app, minutes later; 2026-12-30).
  Typing in an admin form pings the server at most once a minute, with the seconds since the last keypress in `X-PV-Idle`, so the server's
  timer counts from the keypress and never from a late ping (a missing or odd value counts as 0; the timer never moves back);
- asks again when an answer made in PRIVATE mode is ready ([privacy.md](../privacy.md) → Mode of a request, "Asked again"); not for a request that gave its own session
  a new key (lock, a new password or PIN), which only leads on to a fixed page. The page after a logout is made without the PIN;
- adds `Cache-Control: no-store` to every response for a logged-in user.

### Use cases (services)
- `set_pin(*, password, new_pin, now, mode)`: PIN must be exactly 6 digits and not
  trivial (all one digit, or 6 digits in a row up or down); replacing an existing PIN
  needs `mode` PRIVATE; the password check goes through the login limit.
- `reset_pin()`: forgets the PIN (used only by the `reset_pin` command).
- `unlock(session, *, pin, now)`: checks the PIN with the same 5-tries / 15-minute
  limit as login (shared limiter, so the rule exists once); on success sets both keys.
- `lock(session)`: removes both keys. Also called on every login (a `user_logged_in`
  receiver only wires it; the rule lives in the service).
- `lock_now(session)`: the Đóng NSFW button and lock API: `lock` plus a new session key, so a
  request still in flight in another tab cannot write the unlocked keys back.
- The PIN hash is checked before the lock state, so a locked PIN answers as slowly as a
  wrong one.

### Pages and API
| Kind | Path | Purpose |
|:---|:---|:---|
| Page | `/privacy/unlock/` | PIN form (`autocomplete="one-time-code"`, so browsers never save it; numeric keypad); POST unlocks and returns to the admin page in `next` (a local `/admin/` path only); link "Về trang chính (không cần PIN)" |
| Page | `/privacy/pin/` | Set the first PIN, or change it in PRIVATE mode (account password + new PIN twice) |
| Page | `/privacy/lock/` | POST only; locks and goes to the admin home. **Đóng NSFW** in the admin header |
| API | `GET /api/privacy/status` | `{mode}`; passive, never refreshes the timer |
| API | `POST /api/privacy/unlock` | Body `{pin}`; 204, or 401 with one message for wrong or locked PIN |
| API | `POST /api/privacy/lock` | 204 |

Pages extend the admin look; Vietnamese text. All need a logged-in session and CSRF.

### Tests (written first)
- Mode: PUBLIC by default; PRIVATE after the right PIN; back to PUBLIC after 10 minutes
  without activity, after `lock`, after logout, after a new login (admin and API),
  and when `unlocked_at` predates the process start; malformed or missing keys → PUBLIC.
- Passive requests do not extend PRIVATE; normal requests do.
- PIN: wrong 5 times → locked 15 minutes even with the right PIN; same 401 body; PIN
  never logged; trivial and non-6-digit PINs rejected; setting needs the password.
- Admin: every page opens in both modes after the login; anonymous → login. The admin canary
  (`backend/tests/canary/test_admin_canary.py`) finds no NSFW entry on any page without the PIN.
- `Cache-Control: no-store` on logged-in responses.
- Hypothesis property test: for any session contents and times, the mode is PRIVATE
  only when every condition above holds.

### Carried over from the slice 1 review
- Every login clears the privacy keys (see `lock`); tested on both login paths.
- `users.selectors.get_account()` takes no `mode` (machine-local, no vault data); the
  planned "selectors take `mode`" architecture test exempts `users` with that reason.

### Out of scope
Keyboard shortcut and page blanking in the React UI (Phase 9); the visibility filter
that uses the mode (slice 3). The admin idle guard's JavaScript (status poll, leave on
idle) is checked only by page-content tests; a Playwright test covers it in Phase 9.

## Decisions (slice 1, owner, 2026-11-25)
Single account; 5 failures → 15-minute lock with a generic message; login lasts 14 days;
passwords ≥ 12 characters; login API built now; no new dependency (no django-axes).
