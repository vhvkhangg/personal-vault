# Users (`users`)

Status of each slice: [PROGRESS.md](../PROGRESS.md). Privacy design (PIN, privacy mode,
admin gating) is in [privacy.md](../privacy.md); this spec covers what `users` builds.

## Purpose
Let the single owner sign in to their own vault on each machine, and keep the rest of
the house out: a password login with a failed-attempt limit (slice 1), then the 6-digit
PIN that switches the display to PRIVATE mode (slice 2).

## Default sensitivity
Not applicable: `users` stores no vault entries. Its tables are **machine-local** and
are never synced (each machine has its own login and PIN).

---

## Slice 1 — Login

### What the owner gets
- **Exactly one account** per machine (owner decision 2026-11-25), created once with
  `createsuperuser` (README → First run). The database refuses a second account; admin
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
Specified when slice 1 is done (design already fixed in [privacy.md](../privacy.md)).
Carried over from the slice 1 review:
- Every login (admin and API) clears the privacy keys, because Django's `login()` keeps
  session data on re-login; test that both paths leave PUBLIC.
- `users.selectors.get_account()` takes no `mode` (machine-local, no vault data); the
  planned "selectors take `mode`" architecture test exempts `users` with that reason.

## Decisions (slice 1, owner, 2026-11-25)
Single account; 5 failures → 15-minute lock with a generic message; login lasts 14 days;
passwords ≥ 12 characters; login API built now; no new dependency (no django-axes).
