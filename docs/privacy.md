# Privacy design

Requirements: [PROJECT-BRIEF.md §4](PROJECT-BRIEF.md). Coding rules:
[.claude/rules/privacy.md](../.claude/rules/privacy.md). Changing this file needs the owner's
approval (the rule below: owner, 2026-12-22, [plans/nsfw-only.md](plans/nsfw-only.md), built in
slices N1–N4).

## The rule
Someone looking at the screen must not see NSFW. It is a **display** rule, not encryption: both
machines hold everything.

- **An entry is hidden only when its `nsfw` mark is set.** Nothing else hides a record.
- **Only stories, films, people, accounts and collections can get the mark** (`kinds.register(kind, can_be_nsfw=True)`). A collection
  holds only entries of its own kind, normal or NSFW, and an entry that changes its mark leaves those of the other kind (owner, 2026-12-23).
  Clearing it always works, for any kind.
- **The mark is set, cleared or given at creation only with the PIN**; the service refuses otherwise.
- What belongs to an entry (names, pictures, chapters, episodes, stages, decisions, history) is hidden with it. A row that
  links two entries (a credit, a collection item, a source story) shows only if both ends do.
- **The AI reads no NSFW entry**: it has no chunk, and marking one drops its chunks and hides kept answers that cite it.
  Known limit: a question and the words of its limits ("Phải có từ", "Không được có từ") are what the owner typed, so a question
  that names such an entry stays in "Câu hỏi gần đây", and such words stay on its answer, until the app closes (owner, 2026-12-26).
- Reader pages, tags' groups, reference lists, platforms, finance, notes, places, sources
  and articles are never NSFW themselves.
- A **tag** that sits only on NSFW entries is left out of normal pages, with its count; a tag used nowhere
  shows on the machine that gave it its name, so a new tag does not seem lost; on the other one it needs the PIN until a normal entry
  uses it (owner, 2026-12-24: it may have been named for an NSFW entry that waits in a conflict). A group shows unless every tag in it is left out this way; an empty one follows the rule of an unused tag.

## Mode of a request

```mermaid
stateDiagram-v2
  [*] --> PUBLIC: app opens / login
  PUBLIC --> PRIVATE: correct 6-digit PIN
  PRIVATE --> PUBLIC: lock button
  PRIVATE --> PUBLIC: 10 min without user action
  PRIVATE --> PUBLIC: app process restarts
  PRIVATE --> PUBLIC: logout / session lost
```

`PrivacyMode.PUBLIC` is a request that shows no NSFW; `PRIVATE` is one that may. The session holds whether the PIN is open;
what a request may show then depends on its path (`PrivacyModeMiddleware`, N3c, 2026-12-23):

| Path | PIN closed | PIN open |
|:---|:---|:---|
| `/api/nsfw/…` (the NSFW section) | 403 "Nhập PIN để mở phần NSFW.", the same for every path, before any view; not logged in: 401 | PRIVATE, and lists hold only NSFW entries |
| the rest of `/api/…` | PUBLIC | PUBLIC: the same answers as with the PIN closed |
| admin, `/privacy/…` | PUBLIC | PRIVATE |

- The section has the same routes as the API, included once more, so nothing is written twice. `shared.privacy.nsfw_only(request)` is
  true there: lists, search, trash, tag counts and export hold only NSFW entries, and what is created is NSFW. A detail and what hangs on it
  show both kinds, so a normal entry opens there too, which is where it gets marked.
  What is done there to one entry by its id (change, trash and restore it, add a picture) works for both kinds too, as in the admin with the PIN.

- Stored in the Django session as `unlocked_at` plus the time of the last user action.
- PRIVATE holds only if the session carries the id of the running process (random, made
  once per start, stored at unlock), so reopening the app always starts in PUBLIC even with
  an old session cookie or a clock that was moved back (2026-12-21).
- Only user-initiated requests refresh the 10-minute timer. Polling endpoints (sync
  status, job progress) are marked passive and never refresh it, nor does any image a page loads. A page that reports typing says how long ago it was, and the timer counts from then.
- Missing, malformed or expired values give PUBLIC.
- **Asked again**: the mode is decided when a request starts, so for a request in PRIVATE mode the middleware asks the stored session once more when the answer
  is ready. If the PIN ended meanwhile (the lock or a logout in another tab, the 10 minutes), nothing of that answer is sent, not even an error: the section gives its 403, any
  other page leads to the PIN page and from there on (after a save to where the save led, or for a new entry to its list, so nothing is entered twice and no new id is told). What was written stays written. An answer whose body is made while it is sent
  would escape this, so with the PIN it is refused. A message made with the PIN shows only with the PIN (`users/message_storage.py`).
- The PIN is hashed with Argon2, separate from the login password, with an attempt limit.

## Where filtering happens

Only in selectors. Each app's `selectors.py` starts every query from the shared filter in `vault`
(`visible`, `visible_children`, `visible_links`, `in_trash`), which takes the mode as a keyword-only
argument with no default: PUBLIC keeps the rows whose entry has `nsfw=False`, PRIVATE keeps all. So counts, dashboards,
exports and search results are computed from filtered rows, and an NSFW detail is "not found" (404) in PUBLIC mode.

Reader and assistant selectors take no mode: a page is never NSFW, and the assistant reads entries as PUBLIC always.

Special cases:

- **Links** to an NSFW entry vanish on a normal page, with no count or marker.
- **Dedup** on a normal page: an exact match on an NSFW entry returns only "Đã có trong mục NSFW", a
  similar one only "Có thể trùng với một mục NSFW": no id, name or field.
- **Writes without the PIN**: an id resolves through a mode-aware selector, so an NSFW id gives the same 404 as a
  missing one. Constraint errors that hit an NSFW record return the fixed dedup message. Normal changes work without
  the PIN (owner, 2026-12-23): a new order of a work's people leaves hidden ones where they are; the holder of an account and the source
  story of a film change unless the present one is NSFW ("Ô này đang gắn với một mục NSFW. Nhập PIN rồi mở lại trang này để đổi."). Purging an entry deletes its links to NSFW entries too, with the same answer as
  when there are none (owner, 2026-11-27).
- A **person typed on the page of an NSFW work** is created NSFW; the same in an import row marked NSFW, and later rows of that file
  that name the person use the same NSFW one.
- **Import** works without the PIN; a row that says NSFW is then an error without its name (`modules/portability.md` → Privacy notes (import)).
- **Tags are shared** by normal and NSFW entries: renaming or deleting a visible tag without the PIN also changes it on
  NSFW entries, and turning on "Chỉ chọn một" does not look at them. Neither says that a hidden entry uses the tag; such an
  entry with two tags of the group keeps both until its tags are next saved. The same for a second tag that the other machine added before it knew of "Chỉ chọn một".
  Known limit: a used tag that vanishes when its last normal entry drops it must be on an NSFW one.
- **Export**: the normal file reads as PUBLIC, whatever the mode, and never holds an NSFW entry. The NSFW section has its own files,
  only with the PIN and only with NSFW entries (`fiction-nsfw.md`).
- **Sync, backup and indexing** need every row (trash, tombstones, NSFW). Sync and
  indexing read through an internal scope in `vault` that `api` and `admin` cannot
  import directly (import-linter); a backup copies the whole database file and leaves the
  machine only sealed. Sync apply writes through `vault.replica`, which only apply and resolve may
  import. Without the PIN the conflict page and the outbox page leave out whatever touches an NSFW entry (one rule, fail
  closed: `modules/sync.md` → Pages without the PIN); a hidden conflict is told by a yes or no, never a number. A mark made on the other machine
  works here from the sync that brings it, even when the rest of that version waits as a conflict (owner, 2026-12-24).
- **Media and thumbnails** are served only by a mode-aware view, never by whitenoise or
  a guessable static path, and never written to disk unsealed. With the PIN, a picture opened in a tab of its own leads to its admin page: a bare picture could not hide itself when the PIN ends.
- **Caches** are keyed by mode.
- **Model `__str__`** (what the admin's pages say instead: `record_name`, read in the page's mode) returns the id only, for every Entry and child model and for tags
  and tag groups (test-enforced); display names come from selectors. The reference lists show their name.
- **Logs** carry IDs only; `django.db.backends` stays at WARNING so SQL parameters are never printed.

Known limit, for the UI to close (Phase 9): a page already on the screen without the PIN stays as it is when a mark from the other machine arrives; its next request answers 404. The UI asks again when its
window gets the focus back.

## Django admin

Admin is the only UI until Phase 9. After the login every page opens without the PIN and shows everything but NSFW (owner, 2026-12-23).
"Mở NSFW" in the header asks for the PIN; until "Đóng NSFW" or the 10 minutes, entry pages also show NSFW entries, with the box, column
and filter "NSFW".
- An add or change page, and a conflict's "Lưu lựa chọn", carries the mode it was made in (`pv_mode`). Made with the PIN and saved after it ended: nothing is saved and the PIN page
  opens. Made without the PIN and saved with it open: handled without it, so what the page did not show stays as it is.
- Lists take only the filters they offer; the history page names the changed fields only with the PIN.
- "Các hành động gần đây" lists ids only, in both modes.

Admin search keeps name fields out of `search_fields` where a dedicated search endpoint exists.

## Browser-side rules

- No names in the URL path, query string or page `<title>`. Search and dedup terms go
  in a POST body.
- Logged-in responses send `Cache-Control: no-store`, so Back after locking does not
  show an NSFW page.
- Name and search inputs use `autocomplete="off"`.
- When the lock fires (button or idle timer), the UI blanks or reloads the page.
- Rendered markdown drops remote image sources (`nh3` allow-list), so viewing a note
  never contacts a third-party host.

## How it is tested

- **Canary scan** (`backend/tests/`, built in Phase 2 slice 3):
  - The synthetic vault is built once per test process inside a transaction that always
    rolls back; each probe then gets its own savepoint, drive folder and copies of the
    in-memory state (2026-12-21, for speed; `test_canary.py` proves the isolation).
  - The test factory puts `CANARY-PRIVATE` into every NSFW entry (one of each kind that can be, live and in
    the trash) and into its child records, links and pictures.
  - On the normal path (`/api/…`) it calls every registered endpoint with real inputs, with the PIN closed and open: detail with
    the PRIVATE UUID, search and dedup with the PRIVATE name, POST endpoints with bodies.
    URL patterns that are neither scanned nor allow-listed fail the test.
  - It asserts that no body or header contains the canary or a PRIVATE UUID, that no log
    line contains the canary (logs may carry ids, AGENTS.md hard rule 2; Django echoes the
    requested path), and that a PRIVATE detail response equals the one for a random UUID.
  - Differential check: PUBLIC responses are identical with and without the PRIVATE
    fixtures, which catches counts, totals, order and error answers. A probe may leave out
    named keys with a reason next to it (the request's own time; dedup's by-design private
    flags).
  - Positive control: in the NSFW section with the PIN the same scan finds the canary on every data
    endpoint, so the test cannot pass by testing nothing; no list there holds a normal entry's id.
  - With the PIN closed, the section answers every probe with the one 403, under every state of the session (none, garbage, expired,
    unlocked before a restart). Pages outside the API are scanned under those states too.
  - The full matrix (every name, ids also in bodies) sends, per probe, every id of the records its route reads (every
    PRIVATE variant) plus one PRIVATE id of every other kind and the unknown id; a probe without a
    target sends every id (2026-11-27, so the scan grows per module, not per module
    squared). The other states send one PRIVATE id per role (live entry, trashed entry, name, tag,
    every entry type and child model, plus every model the probe's route reads) plus the
    unknown id, and one name, per probe.
  - It looks for PRIVATE text in every form: the canary as written and normalised,
    PRIVATE aliases without the canary, JSON with and without `\uXXXX` escapes. Write
    probes run in a rolled-back savepoint, and any change to a row that belongs to a
    PRIVATE entry (in any app) is a leak.
  - A probe whose answer repeats its own input (the quick check's prefill) has only the
    prefill values read from that input blanked before the search; every other field is
    searched as is, so a leaked match is still found.
  - RAG uses a fake LLM adapter that echoes its retrieved context.
- **Property tests** (hypothesis) for the visibility filter.
- **Architecture tests**: no ORM access in `api.py`/`schemas.py`; no `__str__` other
  than the id on Entry and child models; selectors take `mode`
  keyword-only, except Reader, assistant and the official unit lists.
- **Review**: `/privacy-audit` and the `privacy-reviewer` agent on any diff that touches
  selectors, API, search, export, sync or RAG.
