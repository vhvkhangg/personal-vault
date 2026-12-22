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
  `PV-Chia-khoa-….txt` per key in the owner's Drive folder, written once and never rewritten (2026-12-22).
  Each machine writes back a missing copy, and seals only with a key whose file is in the folder.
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
- **C1** A tombstone lists the records it deleted with it (ids and revs); one here that is not
  listed at its rev holds the delete for the owner. A link that is only emptied never asks (2026-12-22).
- **C2** Every restore moves on to fresh numbers and declares the ones between as given up, so no
  number is used twice (2026-12-22; replaces comparing each received file again). The names the app
  proposes in S5 must never be equal on two machines.
- **C4** Restore carries over what is more hidden, or purged, in the current database when it
  can be read (WAL included); otherwise it asks the other machine to send again everything
  after the last bundle the backup knew, and says so until the answer comes. PUBLIC mode is
  not locked meanwhile (owner). Hides only read ahead (`SeenBundle`) are carried over too, also
  those of a record that is not here yet.
- **C9** Restore works with no readable database: the machine is chosen from the backups found.
  A locked file is not a damaged one: it stops.
- **Restore from the app**: it prepares and checks the copy while running, then swaps it at the
  next start (`start.cmd` starts again by itself); a start with a damaged database opens the
  restore page instead of an error. What `--give-up` does today is a sentence on that page.
- **A7** The daily backup also holds the sealed image keys (kept in the database, so its format does
  not change; a different existing key is never replaced). No second disk (owner: later). Google Drive
  does not tell which files exist only online (verified 2026-12-22), so each machine keeps its own copy
  of the pictures (`media.md`; owner, 2026-12-22).
- **A5** "Lấy lại bản cũ": open a backup in a temporary copy, compare it with now, show both
  versions as the conflict page does, and write the chosen one as a normal new change (it
  syncs). Deleted records too. PRIVATE mode only; taking back never un-hides.
- **A9, A8** Sample files of the final formats as tests; a test of two data folders and one
  sync folder in separate processes; then the owner's rehearsal (Phase 5 slice 10).

## Slices (each ≤ ~400 changed lines; approved: bundle and backup formats, stricter hides)
S1 C3, purged record, resend history (done) · S1b a copy with every push (done) · S2 C13, C6 (done) · S3 C1 (done) · S4 C2 (done) · S5 the key, turning on from a
page, folder kept in the app (done) · S6a image keys in backups (done) · S6b pictures kept on each machine (done) · S7 C4, C9 (now N4 of
`nsfw-only.md`, which also drops C13, C6 and the hides of C4) · S8 restore
from the app · S9 lấy lại bản cũ · S10 one status with the next step · S11 A9, A8. Codex reviews each
while its plan lasts, S1–S4 first.
