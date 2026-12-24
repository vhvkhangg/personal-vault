# Nothing made with the PIN leaves after the PIN ended

Goal: one place asks again whether the PIN still holds, for every answer made in PRIVATE mode, just before it is sent. Today only the pages "Xem bản cũ"
and the picture addresses ask; any other slow page (a place with photos, the picture list, the sync page) is still sent with NSFW names when the owner locked
in another tab or the 10 minutes passed meanwhile. A message made with the PIN shows only with the PIN. No migration, dependency, sync format or new text; PUBLIC answers stay as they are.
Starts from `main` with "a busy machine is not a damaged file" in it (it added the check in `media/api.py`).
Spec: `docs/privacy.md` → Mode of a request (the bullet "Asked again"), `docs/modules/users.md` → How the mode is decided.

## Code (`backend/`)
1. `apps/users/middleware.py`, `PrivacyModeMiddleware._answer`: keep the session key before `self.get_response(request)`, then with the answer in hand:
   - `request_mode(request)` is not PRIVATE (a normal page, the normal API, a form handled as public): the answer as it is, no session read;
   - the request itself gave the session another key: the answer as it is. Only the lock button, a logout, a login and a new password or PIN do that; their answers
     hold no record, and asking would fail them: the new row is still empty in the database, so the owner would be logged out;
   - `response.streaming`: raise `TypeError` (its body would be made after the question; ninja's SSE and JSONL do that too). Nothing streams today; this makes the first one that does fail at once;
   - `services.is_still_private(request.session, now=services.clock.now())` (one indexed read): the answer as it is;
   - otherwise nothing of the answer is used, whatever it is (page, error page, redirect, download, cookies, headers): under `/api/nsfw/` the closed section's own
     403 `SECTION_CLOSED`; anywhere else a redirect to the PIN page. Do not call `close()` on the dropped answer (Django would signal the end of the request).
   Django has turned every exception into an answer and rendered every template by then, and `MessageMiddleware` is inside, so a message kept in the
   session cannot mark it modified again after `is_still_private` cleared that.
2. The way back (`next`) from that PIN page, never with a query (it can hold a searched name):
   - GET and HEAD: `request.path`, whatever the answer was: Django leads from an unknown id to the admin home, so another way back would tell whether the record exists;
   - else, the dropped answer is a redirect: the path of its `Location`, resolved against `request.path` (`urljoin`), so a save that was done leads on to where it led, and is not made twice;
   - else, a `TemplateResponse` whose `context_data` has `answers_get` true: `request.path`;
   - else (a posted page, whose address may answer nothing else): no `next`, so the PIN page leads to the admin home, as "Mở NSFW" already does (`base_site.html`).
   `unlock_view` already refuses a `next` outside the admin.
3. `apps/users/services.py`: `pin_page_address(back_to: str = "") -> str`, the PIN page's address with `next` when given. The middleware, `users/views.py` `set_pin_view` and
   `vault/admin_kit.py` `pin_page` use it (third copy).
4. New `apps/users/message_storage.py`: a message made in PRIVATE mode shows only in PRIVATE mode. Django's own message after a save links to the record, the sync page's counts
   records; when the page that would show it is dropped, its cookie stays and the PIN page would show it. A mixin over Django's storages: `add` puts the word `pv-private` into `extra_tags` when
   `request_mode(self.request)` is PRIVATE; `_loaded_messages` leaves those out when it is not. Two classes, `PinFallbackStorage` (`MESSAGE_STORAGE` in `config/settings/base.py`) and `PinSessionStorage`
   (the try run in `prod.py`); `restore_page.py` as it needs.
5. Remove what this makes needless: in `sync/admin_old_versions.py` `_only_with_pin` the two questions after the view and the `except Http404` (keep the first question, before anything is read, the
   rendering inside `fixed_texts()` and `sensitive_variables`); in `media/api.py` `_picture_response` the `try … finally` with its check; then `still_private` and `STILL_PRIVATE_ATTR` in `shared/privacy.py`,
   the attribute in the middleware and their names in `tests/test_architecture.py`. `SECTION_CLOSED` goes back to the middleware if nothing else uses it.
   Docstrings and comments that tell of the old checks follow.

## Tests first (synthetic data, the fake clock; "ends" = the lock in another tab, a logout in another tab, 10 minutes passing, 10 minutes since the last click with a passive request)
`apps/users/tests/test_still_private.py`, a stand-in view behind the real session, login, mode and message middleware:
- every end × every answer (page, 404, 500, redirect with a message, download with `Content-Disposition` and a cookie): outside the API 302 to the PIN page, inside `/api/nsfw/` 403 with
  `SECTION_CLOSED`; no text, header or cookie of the dropped answer; `no-store`; never Django's 400; the old session does not come back;
- the PIN holds: the answer unchanged, and the click is saved; the present tests of which click counts stay, now through the middleware;
- `next`: GET with a query → the path alone; a GET that redirects → its own path; a posted page → none; the same with `answers_get` → its path; a POST that redirects to `/admin/x/?q=name`, and to a
  relative address → that path alone; the change page of an NSFW entry and of an unknown id → the same answer but for the id;
- an answer that streams: refused with the PIN, sent without it;
- a view that calls `handle_as_public`: its answer as it is; the normal API and pages without the PIN: no further session read (count the queries); with the PIN: exactly one more;
- messages kept in the session: the PIN page, not 400;
- for both storages: a save with the PIN, then the page that would show its message is dropped → the PIN page and the next page without the PIN hold neither the message nor the id; a message made and
  shown with the PIN, and one made and shown without it, show as today.
Real requests while the PIN is open: "Đóng NSFW", `POST /api/nsfw/privacy/lock`, admin logout, logout and login in the section, "Đổi mật khẩu", "Đổi PIN" answer as today; after a
new password the owner is still logged in.
Real pages, each for the lock and for the 10 minutes, with a positive control that shows the canary while the PIN holds (in the app that owns the page): a place page with photos and a tag used only on
an NSFW entry; the picture list and the add page (GET, and a POST that saves: the picture is there once and the PIN page leads to the list); `POST /api/nsfw/media`; the sync page with its PRIVATE counts.
`media/tests/test_closed_meanwhile.py`: the list now gives the PIN page instead of 400. `sync/tests/test_old_pages.py` stays green; only the report test names another function.
`tests/test_architecture.py`: `PrivacyModeMiddleware` stands before `MessageMiddleware`.

Focused checks: `uv run pytest` on `apps/users/tests`, `apps/media/tests`, `apps/location/tests`, `apps/sync/tests/test_old_pages.py`, `apps/sync/tests/test_public_sync.py`, `backend/tests/test_architecture.py`,
`backend/tests/canary/test_admin_canary.py`; then `uv run python scripts/check.py --fast`.

## Left as it is, on purpose
- A normal API request, or a form handled as public, that counts as a click while the lock is pressed: Django's 400, as today. It holds nothing NSFW.
- A write that was done before the PIN ended stays done; the 403 or the PIN page only says that the PIN ended, and the message "đã lưu" is dropped, since it could show on a page without the PIN.
- A lock in another tab while an import file is being imported or cancelled: the file waits on (30 minutes at most), as today; importing it again finds its rows as already here.
- If the session cannot be read at the end, that is Django's 500: nothing is sent when nobody can tell.
- Django keeps the session's data over a new password, and its key over a second login: a lock in another tab in that same moment can be undone. Older than this work and nothing is sent by it; a task of its own.
- The moment between the question and the last byte.

## Ask-first items
None: it only hides more, by the existing rule (PRIVATE ends with the lock and after 10 minutes).

## Done when
Every test above passes, one place asks, the gate is green.
