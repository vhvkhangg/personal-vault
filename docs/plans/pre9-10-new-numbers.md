# pre9-10: a restored machine never reuses a bundle number (S4 of `sync-safety.md`, C2)

**Goal**: a machine restored before Google Drive showed it all its own bundles writes a new bundle under a
number the other machine already received: that bundle is never read there, in silence. After this slice a
restore always moves on to fresh numbers, and the other machine sends back what only it had received.
Below, W is the restored machine, R the other one.

**Read**: `docs/modules/sync.md` → Slice 6 "Fresh numbers after a restore" (the rules of this plan) and
"Catching up after a restore"; Slice 8 "Lost on the way"; Slice 9 "The restore".
**Approved** (owner, 2026-12-21): the design of restore, an additive migration. No format change.

## 1. Fresh numbers (`models.py`, `services/transfer.py`, `services/push.py`)
- `Machine.fresh_from` (positive integer, default 0; "số gói sau khôi phục"). At the end of `restore_catchup` and
  `restore_catchup_giving_up`, only when the restore goes on (nothing lost, nothing waiting), it becomes the
  whole **seconds** from 2026-01-01 UTC to `now`, or K + 1 when that is higher. K = the highest own number known
  (`Machine.sequence`, own receipts, own files in the folder, `through`). Seconds: a push takes longer than one, so the
  numbers never outrun the clock, and two restores of one old copy stay apart.
- `Machine.sequence` stays the last number really written (it is what `through` reads). So an own file that shows
  up before the next push is still received.
- `_push`: K as it uses today. When `fresh_from` > K, this is the first push after a restore: it first calls
  `declare_give_up(K + 1, asked_at=None)` (which keeps a lower number already declared), and numbers the bundle
  `fresh_from + 1`; it goes out even with no item. Later pushes follow on from it by today's rule.

## 2. The range is very long (`services/lost.py`, `services/transfer.py`)
- `give_up_received` no longer writes a row for a number never received; `give_up_own` writes rows only for the own
  files it could read and for the last number.
- A run can hold tens of millions of numbers: `_scan_own`, `_lost_ranges` and their callers keep runs (first, last), never
  a list of numbers.
- So a row no longer proves a number is closed: inside their transactions, `_save_seen` and, for the other machine's
  bundles, `_record_receipt` do nothing for a number at or below the last received one.

## 3. The other machine applies before it gives up (`services/transfer.py`)
- When a bundle that declares `gives_up` is about to be received and bundles of that machine in the range wait
  unapplied: first `_save_seen` it (its hides count at once), then `apply_received` once, then the receipt as
  today. What applied is sent back by the usual rule; only what still waits is given up.

## 4. A later restore (`_scan_own`, `mark_replayed_declared`)
- A run of missing or unreadable own numbers that ends at an own file declaring `gives_up` at or below the run's
  start is not lost. A readable file between them: lost, as today (then `--give-up`).
- Replaying an own bundle that declares g records that declaration (`GiveUp` with `declared_in` and
  `before_sequence` = its number) when no row holds it, so a later ask still starts from g.

## Tests first (`test_restore.py`, `test_lost.py` helpers; test laptop)
- Desktop's bundle 5 was applied by the laptop but is not in desktop's folder when it restores backup 4: the next
  push has a fresh number and `gives_up: 5`; the laptop sends back what 5 held; both equal, nothing open.
- The same when the laptop receives 5 and the new bundle in one pull: 5 is applied, then sent back. When 5 cannot be
  applied there: given up. When 5 creates an entry the new bundle hides: it is never visible in PUBLIC mode.
- File 5 shows up on desktop before its next push: received, `gives_up` is 6, no conflict although the laptop edited
  that record since. After the push: ignored.
- Backup 4 restored, two pushes, the folder on desktop shows neither 5 nor those, backup 4 restored again seconds
  later: all numbers differ and the laptop applies all.
- Two restores in a row without a push between; a restore of a backup older than the first restore: nothing lost.
  A real loss, and a readable file after a missing one inside a declared range, are still reported.
- An ordinary restore with nothing missing: one bundle without an item, no conflict, no problem line on either
  machine, nothing sent back; an edit made after it reaches the laptop.
- `--give-up` with 5 lost: `gives_up` is 5. After a restore that replays "from 5", an ask from 6 declares from 5.
- A backup holding a waiting bundle N: N is delivered with its own bytes, then the fresh numbers.
- A restore refused or left waiting changes nothing. A clock before 2026 or behind K: the bundle opens with the
  real reader and `gives_up` is below its number.
- A give-up over a range of millions writes a handful of rows; update the tests that expect one per number. A pull that
  finishes late does not bring a closed number back. The migration runs forward and back.

**Checks**: `uv run pytest -n 4 backend/apps/sync backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_migrations.py`,
then `scripts/check.py --fast`. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** no path after a restore can write a number this machine may have used before.
