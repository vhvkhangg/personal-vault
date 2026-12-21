# Backup, sync and restore: safe and simple (group 3 of `pre9-review.md`)

Approved by the owner (2026-12-21), who gave Claude full say over this design with two rules:
**losing a key or a password must never lose data** (a leak is the lesser harm; no extreme
protection), and **the owner learns to use it from the screens alone**, no guide file. Each
slice gets its spec section in `sync.md` or `media.md` and a plan. Checked in the code by Claude
and Codex. No real bundle or backup exists, so formats still change freely.

## How it feels to the owner (screens in Phase 9; the backend serves them from now on)
1. **Turn on**: the app finds the Google Drive folder and proposes a machine name; one button.
   The second machine sees the first one's files and joins; nothing to type or remember.
2. **Daily**: nothing to do. One line says "Đã an toàn: sao lưu 08:15, máy kia đồng bộ hôm qua",
   or the one thing to do next, with its button.
3. **A mistake**: "Lấy lại bản cũ" on a record, or a list of what changed or vanished since a day.
4. **A dead disk or a new machine**: the app opens on "Khôi phục từ bản hôm qua?", one button.

Every function above is a service the admin uses now and the UI later: plain states and fixed
Vietnamese texts, no command, no `.env`. The commands stay for tests and emergencies.

## The key
- The app makes the secret itself (random, long) and uses it where the passphrase was; sealing
  does not change. It is kept in three places: Windows on each machine, and a readable file
  `PV-Chia-khoa.txt` in the owner's Drive folder. Each machine writes back a missing copy.
- The file says in a few Vietnamese lines what it is and how to open a backup without this app
  (age, gzip, SQLite are open formats).
- Cost, accepted by the owner: whoever gets into the Google account can read everything.
  The encryption still keeps pictures and names out of Explorer, Drive web and shared links.
- Two different keys in the folder (both machines set up before Drive caught up): keep both,
  try each, seal with the older one.
- A PIN or login password never seals data. Both can be reset on the machine itself; the
  screens for that come in Phase 9 (commands exist).

## Fixes (what each item means: `pre9-review.md`)
- **C3** Drop the timestamp rule (`_covered_prefix`, `_written_ms`, the push's raised time): an
  item's `earlier_revs` prove ancestry.
- **Purged record comes back** (new): created, backed up unsent, purged, pushed: the push leaves
  the chain out and a restore sends the creation again. The tombstone always travels.
- **Resend after a restore is incomplete** (new): applying an own bundle again records its
  changes as sent, so a later "send again" carries them.
- **C13, C6** A hide, or the delete of an entry or image, readable in a file of the other
  machine but not applied yet, hides the record here: in received bundles that wait and in
  readable files after a gap (kept in their own table by machine and number, never as a
  receipt: the highest receipt drives the pull). Same life as today's saved hides.
- Kept as a known limit (slice 9): a given-up hide of an entry already PRIVATE by its module
  default does not pin it. Pinning would turn every such record of a lost bundle into a false
  conflict, for a case that also needs a lost bundle and a later change of role.
- **C1** A tombstone lists its dependents (`entity`, `id`, `rev`, emptied links included); one
  here that is not listed at its rev holds the delete for the owner. The conflict page's
  delete uses the same list.
- **C2** The receiver keeps each file's SHA-256. A received number with other content (or
  Drive's `… (1)` copy) asks the writer to send again from there (slices 8–9 rules).
- **C4** Restore carries over what is more hidden, or purged, in the current database when it
  can be read (WAL included); otherwise it asks the other machine to send again everything
  after the last bundle the backup knew, and says so until the answer comes. PUBLIC mode is
  not locked meanwhile (owner).
- **C9** Restore works with no readable database: the machine is chosen from the backups found.
  A locked file is not a damaged one: it stops.
- **Restore from the app**: it prepares and checks the copy while running, then swaps it at the
  next start (`start.cmd` starts again by itself); a start with a damaged database opens the
  restore page instead of an error. What `--give-up` does today is a sentence on that page.
- **A7** The daily backup also holds the sealed image keys (versioned format; a different
  existing key is never replaced). No second disk (owner: later). The status counts images that
  exist only online, since Drive may keep files in the cloud, and says how to keep them here.
- **A5** "Lấy lại bản cũ": open a backup in a temporary copy, compare it with now, show both
  versions as the conflict page does, and write the chosen one as a normal new change (it
  syncs). Deleted records too. PRIVATE mode only; taking back never un-hides.
- **A9, A8** Sample files of the final formats as tests; a test of two data folders and one
  sync folder in separate processes; then the owner's rehearsal (Phase 5 slice 10).

## Slices (each ≤ ~400 changed lines; approved: bundle and backup formats, stricter hides)
S1 C3, purged record, resend history (done) · S1b the order of a replay (below) · S2 C13, C6 · S3 C1 · S4 C2 · S5 the key, turning on from a
page, folder kept in the app · S6 image keys in backups, images only online · S7 C4, C9 · S8 restore
from the app · S9 lấy lại bản cũ · S10 one status with the next step · S11 A9, A8. Codex reviews each
while its plan lasts, S1–S4 first.

## Left by the S1 review (Astra, 2026-12-21; read from the code, not reproduced yet)
All three come from one cause: after a restore the own files are replayed without knowing which of the
other machine's files had been applied before each of them, so a version can meet its history out of order.
1. The laptop makes R → edited here to S, sent → "send again" → deleted here (D) → restore from before R: S waits
   for ever; nothing is lost and the record stays deleted.
2. The same with S sent again instead of D (older than S1): R arrives after S, a false conflict stays open.
3. The laptop deletes a story → "Giữ bản máy này" sends it and its images → restore: the images are replayed
   before the story comes back and go with it (older than S1): **images lost here**.
Proposed: each bundle says up to which number of the other machine it had applied (bundle version 3, with
S3), and a replay follows that order. Reproduce the three first.
