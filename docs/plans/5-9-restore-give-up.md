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
Round 1 (2026-12-09). Gate green (9/9). Codex's order (replay below K, then the hides) is
right and stays. Spec updated: Slice 9 → Hides (a taken hide becomes a local change).
Owner approved the rule change and the additive migration (2026-12-09).

1. **Blocker (privacy)** — `apps/sync/services/apply.py:710-725` (`enforce_pending_hides`,
   applied rows). A kept hide is only stamped when its entry arrives: no rev, no outbox
   change, so the other machine never gets it, and its next edit (base = the rev written
   here) applies by the rule table and unhides the entry. Scenario: `test_restore.py:500`
   — the send-back creates E, the desktop stamps it; the laptop then edits E from
   `peer_rev` → E is PUBLIC on both. Same on R (`test_lost.py:349`, then a laptop edit).
   Fix: for an applied row's key whose entry is now here, call `apply_hide`; when it
   returns True, record a local hide change (`lost._record_hide_change`, base = the rev
   before); then drop the key. In `resolve.take_there`, call `enforce_pending_hides()`
   after `_finish` (the two changes then chain: resolution rev → hide rev).
2. **Blocker (privacy)** — `apps/sync/services/apply.py:534-540` with
   `transfer.py:289-301`. A hide moved to B (slice 8) is dropped when B applies a version
   of its entry that lacks it; slice 8 assumed B carries the writer's current version,
   hide included, which a restored writer no longer has. Scenario: R holds W's bundle 4
   (waiting, E hidden at r2→r4); W restores with `--give-up` from 4; B carries the
   backup's unsent PUBLIC change r2→r3; R gives up 4 (hide moved to B), B applies r3,
   the key is dropped → E is PUBLIC on R. Fix:
   - New `ReceivedBundle.taken_hides` (JSONField, default `{}`; additive migration):
     `_record_receipt` stores there the hides `give_up_received` returned (they stay in
     `pending_hides` too, so enforcement and the unhide guard do not change).
   - `_apply_bundle_with`: for each taken hide of an entry here after the apply,
     `apply_hide`; True → local hide change as in item 1. Taken hides of absent entries
     are kept as today. Clear `taken_hides` when the row applies or is given up
     (`give_up_received` returns the row's pending hides, taken ones included).
   - Not for B's own verified hides: a trial-write false hide (slice 7 known limit) must
     not become a durable change.
3. **Tests** (each must fail without its fix): item 1 — the two tests above continued
   with a laptop edit based on the rev written here: E stays hidden in PUBLIC mode and an
   unsent hide change exists, pushed with the hide; same through "Lấy bản máy kia".
   Item 2 — the scenario above end to end with the test laptop (E hidden in PUBLIC mode
   after B applies, one unsent hide change); a slice 8 resend whose E item is hidden →
   no new change (no false conflict). Update `test_lost.py:542`: a "public" resend now
   leaves E hidden with an unsent hide change (both hide kinds × present).
4. **Nits** — `lost.py:44` `note_ask` compares with `Machine.sequence`, still the
   backup's during a restore: compare with `max(sequence, last received own)`. Add a test
   of an ask meeting a pending restore declaration (lower number kept; set `asked_at` so
   the "Máy kia nhờ…" line shows) and the reverse order.
