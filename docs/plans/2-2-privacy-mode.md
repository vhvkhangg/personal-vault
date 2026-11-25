# Plan: Phase 2 · slice 2 · Privacy mode

Spec: [modules/users.md → Slice 2](../modules/users.md). Owner approved 2026-11-25.

## Goal
PUBLIC after login; the 6-digit PIN switches to PRIVATE; PRIVATE ends on lock, 10 idle
minutes, app restart, logout or a new login; admin opens only in PRIVATE mode.

## Files
- `backend/shared/privacy.py` — `PrivacyMode` (StrEnum).
- `backend/apps/users/models.py` + migration `0003` — `pin_hash`, `failed_pins`,
  `pin_locked_until` (additive).
- `backend/apps/users/services.py` — one attempt limiter (Pattern: Strategy-free
  dataclass of the two fields) used by login and PIN; `set_pin` (password goes through
  the login limit, so the page cannot be used to guess the password), `unlock`, `lock`;
  PIN rules (6 digits, not trivial).
- `backend/apps/users/selectors.py` — `PROCESS_STARTED_AT`, `privacy_mode(session, now)`,
  `request_mode(request)`.
- `backend/apps/users/middleware.py` — `PrivacyModeMiddleware`: decide mode, clear stale
  keys, refresh on active requests (passive: header `X-PV-Passive: 1` or status path),
  gate `/admin/` (not login/logout), `Cache-Control: no-store` when logged in.
- `backend/apps/users/forms.py`, `views.py`, `urls.py`, templates `users/unlock.html`,
  `users/set_pin.html`, `admin/base_site.html` (Khóa button + 10-minute idle reload).
- `backend/apps/users/api.py` — `/api/privacy/status|unlock|lock` (separate router).
- `backend/apps/users/apps.py` — connect `user_logged_in` → `services.lock`.
- `backend/config/settings/base.py` — middleware after auth; `apps.users` before
  `django.contrib.admin` so its admin template wins. `config/urls.py` — `privacy/`.
- `pyproject.toml` — layers: `middleware`, `views` top; `forms` with `schemas`.

## Tests first (`backend/apps/users/tests/`)
- `test_privacy_mode.py`: selector rules incl. process start, idle timeout, malformed
  keys; hypothesis property test.
- `test_pin.py`: set (password needed, password limit), trivial/invalid PINs, unlock,
  5 wrong → 15-minute lock with right PIN refused, PIN never logged.
- `test_privacy_http.py`: admin redirect in PUBLIC, opens in PRIVATE, login page open;
  lock page/API; status API passive; idle expiry through the middleware with a fake
  clock; login (admin + API) leaves PUBLIC; logout ends PRIVATE; `no-store` header;
  pages contain `autocomplete="off"`.

## Risks
- Template override order: `apps.users` must precede `django.contrib.admin`.
- Middleware runs on every request: keep it to session reads and one clock call.

## Owner can use at the end
Set the PIN at `/privacy/pin/`, open admin with the PIN, lock with **Khóa**.
