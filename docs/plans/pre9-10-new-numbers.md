# pre9-10: a restored machine never reuses a bundle number (S4 of `sync-safety.md`, C2)

**Goal**: a machine restored before Google Drive showed it all its own bundles writes a new bundle under a
number the other machine already received: that bundle is never read there, in silence. After this slice a
restore always moves on to fresh numbers, and the other machine sends back what only it had received.

**Read**: `docs/modules/sync.md` → Slice 6 "Fresh numbers after a restore" (the rules of this plan) and
"Catching up after a restore"; Slice 8 "Lost on the way"; Slice 9 "The restore".
**Approved** (owner, 2026-12-21): the design of restore. No migration, no format change.

## 1. Fresh numbers (`services/transfer.py`, `services/lost.py`)
- At the end of `restore_catchup` and `restore_catchup_giving_up`, when nothing waits (the restore goes on):
  K = the highest own number known (`Machine.sequence`, own receipts, own files in the folder, `through`);
  `declare_give_up(K + 1, asked_at=None)` (it keeps the lower number of a loss declared before) and
  `Machine.sequence = K + 1000` (`RESTORE_NUMBER_STEP`), in one transaction. One function for both.
- Nothing else changes for the next push: it carries `gives_up`, even with no item, and the other machine's
  pull, give-up and send-back do the rest. A waiting `OutgoingBundle` in the copy keeps its number.

## 2. An own range already given up is not lost (`_scan_own`)
- An own file that declares `gives_up: g` carries again what the numbers from g up to it held. While scanning:
  drop from the lost numbers, and from the bundles to replay, every number from g up to that file. So
  a second restore, from a backup older than the first restore, does not ask for the numbers skipped.
- An unreadable or missing number not covered that way is lost, as today.

## Tests first (`test_restore.py`, `test_lost.py` helpers; test laptop)
- Desktop's bundle 5 was received and applied by the laptop but is not in desktop's folder when it restores
  backup 4: the next push is above 1000 with `gives_up: 5`; the laptop receives it and sends back what 5
  held; both machines are equal, nothing open. The late file 5 appearing on desktop afterwards changes nothing.
- The laptop had received 5 but not applied it (it waits): the same, without the send-back: 5 is given up.
- An ordinary restore with nothing missing: one bundle without an item, no conflict, no problem line on
  either machine, nothing sent back; an edit made after the restore reaches the laptop.
- `--give-up` with 5 lost: `gives_up` is 5, not the new number; the number moves on past the highest known.
- A backup holding a waiting bundle N: N is delivered with its own bytes, then the fresh numbers.
- A second restore from the same old backup, and from one made after the first restore: nothing reported lost,
  the records equal the state before it. A real loss beside a skipped range is still reported, alone.
- A restore refused or left waiting changes no number.
- `Machine.sequence` from the database that survived (`through`) counts in K.

**Checks**: `uv run pytest -n 4 backend/apps/sync backend/tests/test_architecture.py`, then
`scripts/check.py --fast`. Known sandbox limit: `test_refused_restore_leaves_every_file_untouched` opens a local socket.
**Done when** no path after a restore can write a number this machine may have used before.
