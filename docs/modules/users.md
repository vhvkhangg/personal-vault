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
- Sign in at `http://127.0.0.1:8765/admin/` with username and password (Django admin
  login page, the only UI until Phase 9).
- After **5 failed attempts in a row** for a username, that username is locked for
  **15 minutes**; the login page shows the generic "wrong username or password" message
  (it never says whether the username exists or is locked).
- A JSON login API for the future React UI: log in, log out, "who am I".

### Models
| Model | Inherits | Fields | Notes |
|:---|:---|:---|:---|
| `User` | `AbstractUser` (exists) | unchanged | UUIDv7 pk (ADR-0002) |
| `LoginThrottle` | `models.Model` | `id` UUIDv7 pk; `key` text, unique (case-folded username); `failures` int ≥ 0; `locked_until` datetime, null | Machine-local, never synced, not an Entry. `__str__` returns the id |

### Use cases (services)
- `check_not_locked(*, username, now)`: raise `LoginLocked` if the key is locked and
  `locked_until > now`.
- `record_failed_login(*, username, now)`: increment `failures`; at 5, set
  `locked_until = now + 15 min` and reset `failures` to 0. Atomic (one row update).
- `record_successful_login(*, username)`: delete the throttle row.

The username is case-folded and NFC-normalised before use, so `Owner` and `owner` share
one counter. Time comes from the clock adapter (`shared`), so tests can move time.

### How login goes through the limit (Adapter pattern)
A custom authentication backend `users.auth.ThrottledModelBackend` wraps Django's
`ModelBackend`: it calls `check_not_locked`, then the normal password check, then
`record_failed_login` or `record_successful_login`. Because Django admin and the API
both call `authenticate()`, both are limited in one place. A locked username fails even
with the right password until the lock ends.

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
- Fifth wrong password locks the username; sixth attempt with the **right** password
  still fails; after 15 minutes (fake clock) the right password works and the counter
  is gone.
- Success resets the counter; case and Unicode variants of the username share a counter.
- Admin login page and API login both go through the limit.
- API: wrong password and locked username return the same 401 body; login without CSRF
  token is rejected; logout ends the session; `/me` needs login.
- Anonymous-operations test updated to allow only `health`, `auth/csrf`, `auth/login`.
- Migration forward/backward; `LoginThrottle.__str__` is the id.

### Out of scope (later slices)
PIN, privacy mode, admin gating and `Cache-Control: no-store` (slice 2); password change
UI (Django admin already has one); two-factor login (not needed for a local-only app).

---

## Slice 2 — Privacy mode
Specified when slice 1 is done (design already fixed in [privacy.md](../privacy.md)).

## Open questions (slice 1)
Asked in chat, ranked, each with a default; answers are folded into the text above.
