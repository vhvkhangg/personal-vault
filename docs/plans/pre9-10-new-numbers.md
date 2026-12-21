# pre9-10: a restored machine never reuses a bundle number (S4 of `sync-safety.md`, C2)

**Goal**: a machine restored before Google Drive showed it all its own bundles writes a new bundle under a
number the other machine already received: that bundle is never read there, in silence. After this slice a
restore always moves on to fresh numbers, and the other machine sends back what only it had received.
Below, W is the restored machine, R the other one.

**Read**: `docs/modules/sync.md` → Slice 6 "Fresh numbers after a restore" (the rules of this plan) and
"Catching up after a restore"; Slice 8 "Lost on the way"; Slice 9 "The restore".
**Approved** (owner, 2026-12-21): the design of restore, an additive migration. No format change.

## 1. Fresh numbers (`models.py`, `services/transfer.py`, `services/push.py`)
- `Machine.fresh_from` (positive integer, default 0; "số gói sau khôi phục"): `_push` numbers a new bundle one
  more than the highest of what it uses today **and `fresh_from`**. `Machine.sequence` stays the last number
  really written (it is what `through` reads), so an own file that shows up before the next push is still received.
- At the end of `restore_catchup` and `restore_catchup_giving_up`, only when the restore goes on (nothing lost,
  nothing waiting), in one transaction: `fresh_from` = the whole minutes from 2026-01-01 UTC to `now`, or K when that
  is higher; and `declare_give_up(K + 1, asked_at=None)`. K = the highest own number known: `Machine.sequence`,
  own receipts, own files in the folder, `through`. One function for both.
- The time makes it hold for two restores of one old copy, when nothing shows the numbers used in between.

## 2. The range can be very long (`services/lost.py`)
- `give_up_received` no longer writes a row for a number never received (the replacement's receipt is above
  them all); `give_up_own` writes rows only for the own files it could read and for the last number.

## 3. The other machine applies before it gives up (`services/transfer.py`)
- Before R records the receipt of a bundle that declares `gives_up`, and R has bundles of that machine received
  but not applied in the range, it runs `apply_received` once: what can be applied is applied (and so is sent
  back); only what still waits is given up.

## 4. A later restore (`_scan_own`, `mark_replayed_declared`)
- An own file that declares `gives_up: g` covers the numbers from g up to it: a missing or unreadable one there is
  not lost. The readable ones are still replayed (their hides and changes count).
- Replaying an own bundle that declares g records that declaration (`GiveUp` with `declared_in` and
  `before_sequence` = its number) when no row holds it, so a later ask still starts from g.

## Tests first (`test_restore.py`, `test_lost.py` helpers; test laptop)
- Desktop's bundle 5 was applied by the laptop but is not in desktop's folder when it restores backup 4: the next
  push has a fresh number and `gives_up: 5`; the laptop sends back what 5 held; both equal, nothing open.
- The same when the laptop receives 5 and the new bundle in one pull: 5 is applied, then sent back. When 5 cannot be
  applied there: given up. File 5 shows up on desktop before its next push: received, both equal. After it: ignored.
- Backup 4 restored, one push, the folder on desktop shows neither 5 nor that push, backup 4 restored again a minute
  later: the two pushes have different numbers and the laptop applies both.
- Two restores in a row without a push between: nothing is reported lost.
- An ordinary restore with nothing missing: one bundle without an item, no conflict, no problem line on either
  machine, nothing sent back; an edit made after it reaches the laptop.
- `--give-up` with 5 lost and 6 readable with a hide: `gives_up` is 5; the hide holds after a second restore of the
  same backup, which reports nothing lost. A real loss outside a covered range is still reported, alone.
- After a second restore that replays the declaration "from 5", an ask from 6 declares from 5.
- A backup holding a waiting bundle N: N is delivered with its own bytes, then the fresh numbers.
- A restore refused or left waiting changes nothing. A clock before 2026 or behind K: K + 1.
- A give-up over 500 000 numbers writes a handful of rows. The migration runs forward and back.

**Checks**: `uv run pytest -n 4 backend/apps/sync backend/tests/test_architecture.py backend/tests/test_owner_text.py`, then
`scripts/check.py --fast`. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** no path after a restore can write a number this machine may have used before.
