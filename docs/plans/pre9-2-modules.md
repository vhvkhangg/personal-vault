# Plan pre9-2: seven everyday bugs in the modules

**Goal.** Fix findings D1, D2, D4, D5, D6, D8 and D9 of `docs/plans/pre9-review.md`. The
specs are updated already; read only the headings named in each part. No migration, no new
dependency, no change of the sync format. For each part: failing tests first, then the
smallest change.

Reuse what exists; keep every other behaviour. Vietnamese texts come word for word from
the specs.

## 1. The app's own export is not a note (D1)
Spec: `portability.md` → Files, Texts (markdown). `apps/portability/render.py`,
`markdown.py`, `selectors.py`.
- One function in `render.py` builds the summary line and one recognises it (same file, so
  they cannot drift); `selectors.py` uses the first, `markdown.py::_row` the second on the
  normalised body, before title rules. The row carries the message as a problem.
- Tests: a real `-all` export of notes (a PRIVATE note with `CANARY-PRIVATE`) and a public
  one, for each importer → error row, nothing importable; the same export with frontmatter
  added or a line above it → still refused; an empty export → refused; a normal note with a
  table, and one that mentions "Xuất lúc" inside a sentence → accepted; a second good file
  in the upload is still checked.

## 2. Privacy choice at creation (D2)
Spec: `vault.md` → Phase 3, writes on any entry. `FictionIn`, `FilmIn`, `PersonIn`,
`AccountIn` and their create handlers; the services already take the argument.
- Add `sensitivity_override: Sensitivity | None = None` and pass it on, as `NoteIn` does.
- Every create schema of an entry (`FictionIn`, `FilmIn`, `PersonIn`, `AccountIn`, `NoteIn`,
  `CollectionIn`, the feed, location and wallet ones) refuses unknown keys (`extra="forbid"`).
- Tests per API: PRIVATE mode + `"PRIVATE"` → PRIVATE at once (hidden in PUBLIC mode, one
  outbox state, never a PUBLIC one); PUBLIC mode + `"PUBLIC"` → the existing refusal;
  misspelt key → 422 and nothing created. Extend the canary create probes with the
  override, as the notes ones have.

## 3. Reading the privacy settings back (D6)
Spec: same table, `GET /api/entries/{id}/sensitivity`. A selector
`sensitivity_settings(entry_id, *, mode)`, a schema, a thin handler. Not PRIVATE mode →
`EntryNotFound` before any lookup.
- Tests: every combination of nsfw and override; an entry PRIVATE by its module default
  (person as acquaintance) reads `{false, null, PRIVATE}`; PUT with one setting changed and
  the other as read keeps the other; PUBLIC mode → the same 404 for a visible, a hidden and
  an unknown id. A canary probe.

## 4. Two Facebook profiles are not one account (D5)
Spec: `people.md` → Slice 4, Matching. `apps/people/links.py`, `selectors/check.py`.
- `clean_link` keeps the one query key that names the account, from a small table of
  (platform domain, path) → key: Facebook `profile.php` → `id`, Pixiv `member.php` → `id`.
  Everything else in the query still goes; case and order of the query do not matter.
- `read` sets `external_id` from that key, or from an account part of digits only, when the
  platform is known; such a digits part stays the handle too. The prefill puts it in the id
  field. Look at every caller of `clean_link` and `read`.
- Tests: `?id=111` and `?id=222` differ; `?id=111&ref=x`, `?ref=x&id=111`, `m.facebook.com`
  → equal; an account stored with only the id is found from the link, and one with the
  digits typed as handle too; another platform's same id is not; an unknown site with
  digits in its path gives no id; `tiktok.com/@a?id=5` ignores the query; a hidden match
  gives only the fixed text.

## 5. A feed with a new address (D4)
Spec: `feed.md` → Rules, "A changed address". `apps/feed/selectors.py`, `services.py`.
- One place decides which items belong to the source's current address
  (`_visible_items`, comparing `source__fetchstate__fetched_url` with `source__url`); the
  source's item count uses the same rule. In `_record_fetch`, a moved source's old items
  are deleted before anything else, whatever the answer was.
- `test_changing_source_address_never_reuses_previous_sites_validators` changes on purpose:
  the old item is gone.
- Tests: after an address change, with no fetch: list, search, count, `save_items` and the
  API and admin lists show none of the old items; the same when the new address arrives by
  sync apply; address put back → shown again; next fetch 200, 304, 403 and network failure →
  old items deleted, a reused key gets the new title; a failed fetch of an unchanged
  address keeps its items; saved articles stay; another source is untouched.

## 6. Import confirmation sees changed references (D8)
Spec: `portability.md` → Preview ("Pressing Nhập…"). `importers.py`, `selectors.py`,
`apps/film/imports.py`, `apps/people/imports.py`, `services.py`.
- The fingerprint also covers what names in the file resolved to: the film's source story
  id (through a field on `CheckedRow`) and `context.people` (id, or new). Only ids and
  normalised names go in, as today it is a hash.
- `PreviewChanged.public_message` becomes "Dữ liệu đã đổi từ lúc xem trước (kể cả truyện
  hay người mà file nhắc tới). Xem lại rồi bấm Nhập."
- Tests: the source story renamed and another given its name between preview and confirm →
  refused, nothing written, the new preview then works; the same for a person; a new person
  who exists by then; an unrelated change → still accepted.

## 7. First appearance says when it is not sure (D9)
Spec: `assistant.md` → Slice 5 (First appearance, Lookup page, API, Texts) and the "Facts"
row of the slice 6 texts. `reader/selectors.py::link_sections`, `assistant/lookups.py`,
`retrieval.py`, `schemas.py`, `admin.py`, `templates/assistant/lookup.html`.
- `PageLookup.possible: list[Appearance]`; `appearances` and `first` hold certain ones only.
  Shared names come from the pages `_chapters` already reads (visible in the mode only).
- `link_sections` gives the link's status next to its section, so the first certain and the
  first possible link of a chapter can both be found.
- Pages in `possible` are dependencies of the answer, as `appearances` are (a page hidden
  later must take the answer with it).
- Tests: `North/Star` and `South/Star` with `[[Star]]` in chapter 1 and `[[North/Star]]` in
  chapter 4 → for North first is chapter 4 and chapter 1 possible, for South only chapter 1
  possible; `[[Star|A figure]]` (changes the existing ambiguous test); an alias two pages
  share; a possible link before a certain mention in one chapter → certain; ambiguous plus
  missing heading; a page sharing the name but hidden in this mode does not count as
  sharing; the three facts texts; page and API output.

## 8. Types with django-stubs 6.1.3
Already installed in this checkout: mypy reports 3 errors where `annotate(**{NAME: …})` gets a
`dict[str, object]` (`people/selectors/accounts.py`, `film/selectors.py`). Fix the types
without `type: ignore`, `cast` or renamed annotations.

## Approved by the owner (2026-12-21)
The whole list and D4's hide-and-delete of unsaved articles of an old address.

## Checks to run
The test files of each app touched, `backend/tests/test_architecture.py`,
`test_owner_text.py`, `test_api.py`, the canary with `-k` on the probes of the changed
endpoints, then `check.py --only format`, `lint`, `types`, `imports`, `messages`.

## Done when
Every test line above exists and passes, and no other test had to be weakened; name each
existing test you changed and why.
