# Plan 5.9 — Restoring past an own lost bundle

Spec: [modules/sync.md → Slice 9](../modules/sync.md) (read Slice 8 first: `GiveUp`,
`AppliedChange`, the send-back). W is this machine (restoring), R the other one, K the
first own bundle above the backup that is missing or unreadable, L the last own number
known (`through`, highest own file, last received own). The R side (give up, send back)
already exists from slice 8; this slice adds the W side and closes slice 8's leftovers.

## Goal
`restore_backup <file> --give-up` replays own bundles below K, gives up K..L, keeps the
hides of the readable given-up files, and declares the give-up; W's next push carries
`gives_up: K`, R sends back what it had applied from K..L, W applies it.

## Approved ask-first items
None needed: no migration (every field exists), no format change, no dependency. If the
work seems to need one, stop and report.

## Settled with this plan (owner, 2026-12-09; recorded in the spec, Slice 9)
Local hide only where it changes something; hides of entries not here stay saved until
the entry arrives; a send-back is sent again when its bundle is given up; the restore
declaration shows no admin line (the command already printed it).

## Files and functions
1. **Command** — `management/commands/restore_backup.py`: `--give-up` (refused with
   `--list`, like `--yes`) calls `services.restore_backup_giving_up`. Before "yes" (and
   with `--yes` too) it prints, when numbers are given up: "Bỏ hẳn các gói
   {K:06d}–{L:06d} của máy này. Những gì máy kia chưa nhận từ các gói này sẽ mất; những gì
   nó đã nhận sẽ được gửi lại ở lần đồng bộ tới." (one number: "gói {K:06d}").
2. **Backup service** — `services/backup.py`:
   - `RestoreChoice(backup: BackupFile, given_up: range)` (frozen, exported); `confirm:
     Callable[[RestoreChoice], bool] | None` (update the existing callers and tests).
   - Public `restore_backup(name, *, now, confirm)` and `restore_backup_giving_up(name, *,
     now, confirm)`, both thin over `_restore(name, *, now, confirm, catch_up)` where
     `catch_up` is `transfer.restore_catchup` or `transfer.restore_catchup_giving_up`
     (`# Pattern: Strategy`; no boolean flag).
   - Messages: `CatchUp.lost` (normal restore only): "Thiếu hoặc không đọc được gói đồng
     bộ của máy này: {numbers}. Nếu các gói này đã mất hẳn, chạy lại lệnh với
     --give-up." `CatchUp.waiting` (both): today's "Thiếu hoặc chưa xử lý được gói đồng bộ
     của máy này: {numbers}." (no `--give-up` hint: giving up would not help).
3. **Catching up** — `services/transfer.py`:
   - `CatchUp(lost: tuple[str, ...], waiting: tuple[str, ...], given_up: range)` (frozen).
   - Replace `_receive_restore_history` with `_scan_own(session, *, through) ->
     tuple[dict[int, bundle.Bundle], list[int]]`: opens each own number from
     `max(machine.sequence, last received own) + 1` to L; readable bundles by number,
     lost numbers (missing or unreadable). It records nothing.
   - `restore_catchup`: lost → `CatchUp(lost=ranges)` (grouped by `_bundle_numbers`);
     else `_record_receipt` each opened bundle in order, `_pull`, `apply_received`,
     `waiting` as today.
   - `restore_catchup_giving_up`: no lost number → as `restore_catchup`. Else
     `_record_receipt` the opened bundles below K only; then, one transaction,
     `lost.give_up_own(first=K, last=L, hides={n: verified_hides(opened[n]) for
     readable n ≥ K}, now=now)`; then `_pull`, `apply_received`, `waiting`;
     `given_up = range(K, L + 1)`.
4. **Give-up bookkeeping** — `services/lost.py`:
   - `give_up_own(*, first, last, hides, now)`: a `ReceivedBundle(machine=own, …,
     received_at=applied_at=given_up_at=now)` for each number in [first, last]. Each hide
     (NSFW wins across files): entry here and `replica.apply_hide` changes it → a local
     change (`base` = rev before, new rev, `restamp`, `vault.record_change`); entry here
     and already hidden as asked → nothing; entry not here → saved in that number's row
     `pending_hides` (item 5). Then `declare_give_up(first, asked_at=None)`.
   - `declare_give_up(number, *, asked_at)`: the one pending own `GiveUp` gets `from =
     min`, or is created with `asked_at`. `note_ask` calls it (`asked_at=now`) after its
     "above my highest" check. A row with `asked_at` null shows no admin line.
   - `recovery_push`: when `gives_up` is set, `send_backs` also holds the send-back rows
     with `resent_in ≥ gives_up` (their records go again); `mark_pushed` already sets
     their `resent_in = B`.
5. **Hides of entries not here** — `services/apply.py`:
   - `_apply_bundle_with`: read the row's `pending_hides` inside the transaction and
     keep, instead of `{}`, those whose entry is not here after the apply.
   - `enforce_pending_hides`: rows not applied as today; applied rows with saved hides:
     an entry now here gets `stamp_pending_hide` and its key removed from the row; an
     absent one stays. It already runs after each apply, `retry_held` and `take_there`, so
     a held version written later is hidden in the same transaction.
6. **README** "Restore a backup", step 2: after "wait for Drive and retry", add: "If
   Drive will never have them (deleted or damaged), run `scripts\restore.cmd <filename>
   --give-up`: it lists the bundles it gives up; the other machine sends back what it had
   received from them at the next sync, the rest is lost."

## Tests to write first (one line per rule)
- Desktop pushes 1..5 (5 hides E, PUBLIC at the backup after 3, and edits F); file 4
  deleted (then: damaged). Normal restore refuses naming 000004 and `--give-up`;
  `--give-up --yes` prints 000004–000005, replays 1..3, rows 4..5 given up, E hidden in
  PUBLIC mode with a new rev and an unsent outbox change, F at the backup state.
- Lost number above the highest file (live sequence 6, files to 5): 6 given up.
- `--give-up` with nothing lost restores as before; a declined "yes" changes nothing;
  `--list --give-up` refused; a still-waiting own bundle gives the old message, no hint.
- A hide in 5 for an entry already hidden here: no new rev, no outbox change. For an
  entry not here: saved on row 5; the laptop's send-back creates it PUBLIC → hidden.
- Next `sync_now`: bundle 6 with `gives_up: 4`, the unsent changes and E's hide change;
  own file 4 reappearing later is ignored.
- End to end W: the laptop had applied desktop 4 and 5 and sends back (items base null,
  histories from those items): F equals the laptop; E has one open conflict, hidden in
  PUBLIC mode. A laptop that never got 4/5 sends nothing; F stays at the backup state.
- R side (desktop as R): laptop restores with give-up (`gives_up: 4`, bundle 6, no item
  of 4..5) after the desktop applied laptop 4..5 → the desktop's next push sends their
  records back (slice 8 code, one test).
- Kept hides (desktop as R): laptop 2 creates E, held as CLASH; laptop 3 refused, laptop
  4 hides E (received, waiting); laptop 5 `gives_up: 3` without E → 5 applies, E's hide
  kept on row 5; the clash is freed → `retry_held` writes E hidden in PUBLIC mode, the
  key leaves the row, an unhide then works. Same through "Lấy bản máy kia".
- Send-back lost twice: the desktop's send-back bundle X deleted; the laptop asks from X
  → the next push carries those records again; `resent_in` updated.
- Slice 8 leftovers: a conflict held before a resend → the resend's item replaces the
  held version (one open conflict, newest laptop version); a waiting resend given up by
  a second resend → its moved hides stay enforced (and block an unhide) until that applies.
- The canary stays green.

## Risks
- `_decide` is not touched. A failing existing test is a finding to report, not to loosen.
- In the give-up path no own number ≥ K may become a bundle that applies.
- Kept hides only ever add a stamp; they never remove one.

## Owner can use
After a disk failure that took an own bundle: `scripts\restore.cmd <file> --give-up`.

## Done when
- The tests above fail before and pass after; the full gate passes
  (`uv run python scripts/check.py`).
- Claude runs `/privacy-audit` and the `privacy-reviewer` agent in `/review`.
- Commits by part, English messages: restore give-up (1–4, 6), kept hides and send-back
  (4 `recovery_push`, 5).

## Review
Round 2 (2026-12-09). Round 1 items are fixed; gate green (9/9); migration 0011 fine
(additive, forward and back tested). Spec updated: Slice 9 → Hides ("honoured" defined).

1. **Blocker (privacy)** — `apps/sync/services/apply.py:533-538` with
   `lost.py:85-95` (`apply_taken_hides`). At receipt B's `pending_hides` (taken hides
   included) are enforced, so the entry is already stamped when B applies.
   `apply_hide` then reports "already hidden" unless B's item overwrote the entry (APPLY),
   and the key is dropped with no rev and no outbox change: a stamp alone, the case round
   1 forbade. Scenarios (desktop = R): B's E item is SKIP (B's rev = the rev here, e.g.
   the backup's unsent change already applied from the lost bundle 3); BOTH_EDITED (a
   local edit here) or DELETED_THERE; held as CLASH/MISSING_LINK, later retried (CLASH
   skips the base check). In each, the laptop's next version of E (an edit based on the
   rev here, or its resolution of the conflict) applies here PUBLIC → E is listed in
   PUBLIC mode on both machines.
   Fix: in `_apply_bundle_with`, after the writes, for each taken hide: entry not here →
   keep on the row (as now); entry here and **honoured** → nothing; otherwise
   `stamp_pending_hide` then `lost._record_hide_change(base = rev here)`, without asking
   `apply_hide`. Honoured = B carries an upsert of that entry whose own version holds the
   hide (`received_hide(item.prepared)` is not None, and is NSFW when the taken hide is
   NSFW), whatever the item's outcome. A tombstone or a PUBLIC version is not honoured.
   `apply_taken_hides` stays for the absent-entry path (the entry is just written there,
   so no stamp can fool it) and for `give_up_own`.
2. **Tests** (each must fail on today's code), beside
   `test_a_given_up_waiting_hide_follows_the_resend`, both hide kinds: B's E item SKIP;
   BOTH_EDITED, then the laptop's resolution (keep / take) arrives; DELETED_THERE (resent
   tombstone vs a local edit), then the laptop's resolution; CLASH-held, then retried.
   Each: E not in `list_entries(mode=PUBLIC)` at the end, one unsent hide change pushed
   with the hide. Plus: B's E item hidden (SKIP or conflict) → no new change.
3. **Nits** — `apply.py:7-10`: the module docstring says nothing here writes an outbox
   change but one; taken hides now do. `lost.py:54` with `transfer.py:450-458`: an ask
   from K pulled during a give-up restore is dropped (rows K..L do not exist yet) and
   logged as "unwritten"; create the given-up rows before `_replay_restore` and keep the
   hides after it (the declaration already covers the data; only the admin line and the
   log are wrong).
