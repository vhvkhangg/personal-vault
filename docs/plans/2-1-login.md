# Plan: Phase 2 · slice 1 · Login

Spec: [modules/users.md → Slice 1](../modules/users.md). Owner approved 2026-11-25.

## Goal
The owner signs in to their single account (admin page or API); 5 failed attempts lock
login for 15 minutes; a second account cannot exist.

## Files
- `backend/shared/clock.py` — `Clock` protocol + `SystemClock` (UTC now). Adapter.
- `backend/apps/users/models.py` — `User.is_owner`, `failed_logins`, `locked_until`;
  constraints `users_single_account` (unique `is_owner`) and `users_is_owner_true`.
- `backend/apps/users/migrations/0002_*.py` — additive; dev DB has no users.
- `backend/apps/users/selectors.py` — `get_account()` (the one row or `None`).
- `backend/apps/users/services.py` — `LoginLocked`, `check_not_locked`,
  `record_failed_login`, `record_successful_login`; constants `MAX_FAILED_LOGINS = 5`,
  `LOCK_DURATION = 15 min`.
- `backend/apps/users/auth.py` — `ThrottledModelBackend(ModelBackend)`; takes "now" from
  a module-level `SystemClock` (tests pass a fake through the services instead).
- `backend/apps/users/schemas.py`, `api.py` — router `/api/auth/`: `csrf`, `login`
  (CSRF checked with ninja's `check_csrf`, same 401 for wrong or locked), `logout`, `me`.
- `backend/apps/users/admin.py` — no add/delete permission.
- `backend/config/api.py` — mount router; anonymous allow-list gets `csrf`, `login`.
- `backend/config/settings/base.py` — `AUTHENTICATION_BACKENDS`, min length 12.
- `pyproject.toml` — import-linter: `auth` sits with `api | admin` above services.

## Tests first (`backend/apps/users/tests/`)
- `test_single_account.py`: second `create_user` raises `IntegrityError`; admin has no
  add/delete permission.
- `test_login_limit.py`: services with explicit `now` (lock at 5, stays locked with
  right password, unlocks after 15 min, success resets, no-op without account);
  backend path through `authenticate()` including a wrong username.
- `test_auth_api.py`: csrf cookie, login 200/401 (same body wrong vs locked), CSRF
  missing → 403, logout 204, `/me` 401 then 200; admin login page locked after 5.
- Update `backend/tests/test_api.py` anonymous allow-list.

## Risks
- `authenticate()` swallows `PermissionDenied`; the backend returns `None` when locked
  instead, so callers see a normal failure (intended: lock is not revealed).
- Admin `UserAdmin` writes the user directly; accepted because `users` is not synced
  (spec).

## Owner can use at the end
Create the account (README) and sign in at `/admin/` on the dev server; the real run
waits until the owner runs `scripts\start.cmd`.
