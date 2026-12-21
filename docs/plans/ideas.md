# Ideas from well-known open-source projects

Codex compared the module specs with Yamtrack, Ryot, Monica, Karakeep, Actual, Firefly III,
FreshRSS, Miniflux, Immich, Khoj and SilverBullet (2026-12-21); Claude checked what exists
here against the specs. Ideas only, no code (several are GPL or AGPL). Approved by the owner
(2026-12-21): the first two groups after the sync and restore work (group 3 of
`pre9-review.md`), each still with its own spec to approve; the rest where its heading says.
An item leaves this file when it gets a spec, and the file goes when it is empty.

## Before real data (missing history cannot be filled in later)
- **Unknown watch date** (`film`, S; Yamtrack): an episode can be watched with no date; today
  a missing date becomes today, also for a whole season.
- **Reading and watching runs** (`Work`, M; Yamtrack): each reread or rewatch keeps its own
  dates and note.
- **Full export that can be read back** (`portability`, L; Ryot): a versioned JSON of
  everything, tested by rebuilding an empty vault. Was deferred; PRIVATE mode only.
- **Possible duplicate transactions** (`finance`, S; Actual): same wallet, amount, direction
  and near dates, as a list to look through; never merged by itself.
- **Compare a wallet with its real balance** (`finance`, M; Actual): type the bank's balance on
  a date, see the difference and the entries behind it.
- **Image check** (`media`, M; Immich): which images are missing, damaged or not downloaded
  yet on this machine; read-only.

## Asked by the owner (2026-12-21)
- **Update check**: every technology of the project (Python packages, Python, uv, Git, Ollama and
  its models, CI actions, agent tools; the UI's packages and font later) with the version in use,
  the newest one and whether it is worth taking. It only looks, it never updates. It sends public
  package names to the official sources, nothing else. Needs its own spec.

## Small, any time
- **Only canon** for a question (`assistant`, M; Khoj), before ranking and for facts too.
- **Words a source must or must not have** (`assistant`, S; Khoj).
- **Corrected headlines** (`feed`, S; Miniflux): an unsaved article follows its source; a
  saved one does not change.
- **Tracking parts of links** (`feed`, S; Miniflux): ignore `utm_…` when looking for an article
  already saved, and open the clean link.

## With the UI (Phase 9)
- Collections that fill themselves from saved filters (M; Karakeep); notes with no tag and no
  collection (S; Karakeep); next episode, with a warning about a gap (S; Yamtrack, Ryot);
  the sentence around each backlink (M; SilverBullet); jump to a page, recent ones first (S;
  SilverBullet); saved news searches (S; FreshRSS); sync status that says the next safe step
  (S; Actual; most of the texts exist).

## With the journal (Phase 10)
- One event shared by several people (M; Monica): PRIVATE by default, hidden when one is.

## Not now
- One payment split over categories (L; Firefly III): two entries do the same today.
