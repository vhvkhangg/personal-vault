# N3c — The NSFW section: its own API path and its own export

**Goal.** The later UI gets two separate sets of pages. Under `/api/…` nothing NSFW ever shows, PIN entered or not. Under `/api/nsfw/…`, only with the PIN, lists, search,
trash and export hold only NSFW entries. In the admin the owner can download the NSFW entries as files of their own. Runs after N3b.

**Read first.** `docs/privacy.md`, `docs/plans/nsfw-only.md`, `docs/modules/portability.md` → export, `docs/modules/users.md` → Slice 2.

## The path decides (`config/urls.py`, `users/middleware.py`)
- The same URL patterns are included twice; `api.urls` is read once:
  `path("api/nsfw/", (patterns, app_name, "api-nsfw"))` before `path("api/", …)` (tried 2026-12-23: resolves and reverses both ways). No router is written twice.
- `PrivacyModeMiddleware`, for a path under `/api/nsfw/`: not logged in → 401 as the API answers it; no PIN open → 403 `{"detail": "Nhập PIN để mở phần NSFW."}`, the same for every path, known or
  not, before any view runs; PIN open → PRIVATE, and `shared.privacy.nsfw_only(request)` is true. For any other path under `/api/`: always PUBLIC, `nsfw_only` false. Every other path (admin, `/privacy/`) as today.
- The timer is unchanged: any user action extends an open PIN, passive ones do not. `api-nsfw:media_small` is passive like `api:media_small`; so is the upload path in `media/middleware.py` handled alike for both.
- `GET /api/privacy/status`, unlock and lock speak of the session, not of the path: they answer the session's mode (`users.selectors.privacy_mode`), so the idle guard and the Reader page keep working.

## What the section answers
- **Lists hold only NSFW entries**: stories, films, people, accounts, collections, `/entries`, trash, global and module search, the count beside each tag. Their selectors take `only_nsfw: bool = False`, applied in one
  function of `vault` beside `visible`; `api.py` passes `nsfw_only(request)`. The admin passes nothing and stays as it is. "Dọn thùng rác" there empties only NSFW entries; on the normal path only normal ones, as now.
- **A detail and what hangs on it hold both** (names, tags, credits, relationships, a person's accounts and works, pictures, a collection's items by the N3b rule): plain PRIVATE mode. So a normal entry opens there too, which is how it gets marked.
- **Creating**: the path says the mark. `nsfw` leaves the create payloads (`FictionIn`, `FilmIn`, `PersonIn`, `AccountIn`, `CollectionIn`; an unknown key is ignored or refused as each schema does today):
  under `/api/nsfw/` a new story, film, person, account or collection is NSFW, elsewhere normal. A kind that cannot be NSFW is refused there with `KindCannotBeNsfw`.
- Marking and clearing: the existing entry endpoint, which without the PIN keeps refusing; so only its `/api/nsfw/` address works.
- Dedup and the account check answer as PRIVATE there: names and links of both kinds.
- Reader, assistant, finance, sync, feed, places and notes have no NSFW entry: their lists are empty or the same there. No special case, no extra code.

## Export
- `/api/nsfw/export` lists only the modules whose kind can be NSFW; `/api/nsfw/export/{module}` gives only the NSFW entries, title "Truyện (NSFW)", file `fiction-nsfw.md`; another module is 404. Links in a row (source
  story, people, tags) name both kinds. `export_module` and `RowSource` take the scope; the normal file stays PUBLIC and byte for byte as before. The cross-site refusal and the log line (module and count of nothing else) are the same.
- Admin home, export box: with the PIN, each of those modules has a second link "Truyện (NSFW)" to the section's address. Without the PIN: today's box.
- **Pictures in the admin**: a page drawn with the PIN links small and full pictures through `api-nsfw:`, else an NSFW entry's pictures would vanish. One helper builds every media and export address from the request's mode;
  `media/admin.py`, `location/admin.py`, `portability/templatetags` use it.

## Tests first
1. Middleware: every rule above; `/api/fiction` with the PIN open equals the answer without it; unknown path under `/api/nsfw/` closed → 403, open → 404; status in both states; timer and passive paths.
2. Each list, search, trash and tag count in the section: only NSFW; hypothesis property over any mix of marks for one entry list and for search. "Dọn thùng rác" both ways.
3. Create under both paths, each kind; marking from the section only.
4. Export: only NSFW rows, links of both kinds, 404 for notes, the normal file unchanged, 403 without the PIN; admin links per mode; NSFW picture seen on the admin page with the PIN.
5. **Canary**: the normal path runs with the PIN closed **and open** (same answers, no marker); the positive control moves to `/api/nsfw/`; the section closed answers the one 403 for every probe. New check: no list of the section holds a normal
   entry's id. States and probes that only repeated the old mode matrix may go; say which and why in the report.
6. Architecture: only the middleware decides the mode and `nsfw_only`; every API list of a kind that can be NSFW passes `only_nsfw`.

Run the focused tests of the apps touched and both canary files, then lint, format, types, imports, messages.

**Done when** the tests pass and the owner can download "Truyện (NSFW)" from the admin home with the PIN.
**Approved ask-first item**: the privacy rule change (owner, 2026-12-22, the design in `nsfw-only.md`).
