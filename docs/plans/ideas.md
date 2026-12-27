# Ideas from well-known open-source projects

Codex compared the module specs with Yamtrack, Ryot, Monica, Karakeep, Actual, Firefly III,
FreshRSS, Miniflux, Immich, Khoj and SilverBullet (2026-12-21); Claude checked what exists
here against the specs. Ideas only, no code (several are GPL or AGPL). Approved by the owner
(2026-12-21); the group to have before real data is built (2026-12-25 to 2026-12-26). Each still
needs its own spec to approve, when its heading says.
An item leaves this file when it gets a spec, and the file goes when it is empty.

The update check, the full export and the image check moved to `before-ui.md` (2026-12-27).

## With the UI (Phase 9)
- Collections that fill themselves from saved filters (M; Karakeep); notes with no tag and no
  collection (S; Karakeep); next episode, with a warning about a gap (S; Yamtrack, Ryot);
  "Đọc lại" / "Xem lại", one press that starts a run today and sets the status (S);
  the sentence around each backlink (M; SilverBullet); jump to a page, recent ones first (S;
  SilverBullet); saved news searches (S; FreshRSS); sync status that says the next safe step
  (S; Actual; most of the texts exist).
- A date the API gets as a number is read as a day (0 becomes 1/1/1970) in `film`, `finance` and
  `people`: accept only `YYYY-MM-DD`, in one shared type (S; Codex, 2026-12-25).

## With the journal (Phase 10)
- One event shared by several people (M; Monica).

## Not now
- One payment split over categories (L; Firefly III): two entries do the same today.
