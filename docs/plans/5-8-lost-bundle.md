# Plan 5.8 — A bundle of the other machine lost for good

Spec: [modules/sync.md → Slice 8](../modules/sync.md). Owner approved 2026-12-09. Read it
first; W is the machine whose bundle is lost (the writer), R the one waiting. Background:
the rule table (`apply._decide`) and the pull loop (`transfer._pull_machine`).

## Goal
The owner clicks one button on R; R asks, W sends again the current state of every record
its bundles from N held, R gives up the lost numbers and goes on. Format version 2.

## Approved ask-first items (owner, 2026-12-09)
- Sync format change: bundle `version` 2 (`earlier_revs`, `gives_up`, `asks`); version 1
  is refused as `UnknownBundleFormat`. The machine file keeps its own version 1 (new
  constant `MACHINE_VERSION = 1`): its content does not change.
- Additive schema migrations only (no data migration): `vault.SyncChange.bundle`,
  `sync.ReceivedBundle.given_up_at`, new `sync.AppliedChange` and `sync.GiveUp`.
- One import-linter allow-list line: `apps.sync.services.lost -> apps.vault.replica`.

## Settled with this plan (recorded in the spec, Slice 8)
Resend and send-back items have `base_rev` null; an ask travels once and the button asks
again; W notes an ask on receipt; W's line says "Máy kia".

## Files and functions
1. **Format** — `apps/sync/bundle.py`: `VERSION = 2`; `Bundle` gains `gives_up: int |
   None` and `asks: dict[str, int]`; `make_bundle(..., gives_up, asks)` keyword-only.
   `read_bundle` refuses (`UnknownBundleFormat`): `gives_up` not null and not an int with
   1 ≤ gives_up < sequence; `asks` not a dict of machine name (`MACHINE_NAME_PATTERN`) →
   int ≥ 1. Tests' `laptop.deliver` gains the same two optional parameters.
2. **Items** — `apps/sync/records.py`:
   - `pending_items`: every item gets `earlier_revs`: the sorted set of every `base_rev`
     and `rev` of the coalesced changes, minus the item's `base_rev` and `rev`.
   - `unsent_items(*, resend: Collection[tuple[str, UUID]])` → (unsent change ids,
     items), one transaction. Records in `resend` get the resend form, the others the
     normal form; the unsent ids include those of resent records (they are carried).
   - Resend form: state now (`record_of`), upsert with the record's rev; absent: a
     tombstone with the rev of its last outbox tombstone, else of its `sync.Tombstone`,
     else no item (gone with another record). `base_rev` null; `earlier_revs` = sorted
     (every outbox `base_rev`/`rev` of the record ∪ every `AppliedChange.revs` of it) minus
     `rev`. Outbox revs come from a new `vault.internal` function.
   - `recovered_ids`: walk back from `rev` **and from each of `earlier_revs`** (an own
     resend replayed after a restore covers changes its base does not name).
3. **Rule** — `apps/sync/services/apply.py`:
   - `_check`: the key set includes `earlier_revs` (a list of UUID strings, else
     `RefusedRecord`); `_Item.earlier: frozenset[UUID]`.
   - `_decide`: `based_here = base == here or covered or (here is not None and here in
     earlier)`, for peer and own bundles. When an item continues a held conflict, its
     `earlier` (and `raw["earlier_revs"]`) becomes its own ∪ its original base ∪ the held
     item's; the base becomes the held base as today.
   - `_retry_pass`: a peer conflict is retried when the rev here is its base or in its
     `earlier`.
   - `_record_outcome` (new keyword `own`) and `resolve.take_there`: each applied peer item
     adds an `AppliedChange` (base if any, earlier revs, rev, as strings).
   - Own replay: covered changes are marked sent with `bundle` = the own bundle number.
   - `_apply_bundle_with` reads the header too (`_read_items` returns the bundle and its
     items). Applying a peer bundle B with `gives_up` G: if `AppliedChange` rows exist for
     (that machine, G ≤ sequence < B), create the send-back `GiveUp(machine, from=G,
     before=B)` in the same transaction.
   - Hides from a refused bundle: `verified_hides` and `_hide_from_waiting` check each item
     on its own and keep the hides of the items that pass (a bad `created_at` still
     refuses all). One refused item no longer drops the others' hides.
4. **Give-up bookkeeping** — new `apps/sync/services/lost.py` (export what admin and
   tests use from `services/__init__.py`). Three kinds of `GiveUp` row, by field:
   *ask* (machine ≠ own, `asked_at` set), *send-back* (machine ≠ own, `asked_at` null),
   *declaration* (machine = own). Functions:
   - `ask_resend(*, machine, sequence, now)` (owner): refused with `AskRefused` (fixed
     text) unless a `SyncProblem` for that other machine has a kind in `ASKABLE = {GAP,
     UNREADABLE, UNKNOWN_FORMAT, CANNOT_APPLY}` and that very number. Creates or updates
     the machine's one open ask: `from = min`, `asked_at = now`, `asked_in = None`.
   - `note_ask(number, *, now)`: above `Machine.sequence` → ignored, logged (number only).
     Else the one pending declaration gets `from = min(from, number)`, or is created
     with `asked_at = now`.
   - `give_up_received(machine, *, first, before, now)`: every number in [first, before)
     not applied: rows never received are created; waiting rows get `given_up_at = now`,
     `applied_at = now`, `pending_hides = {}`, and each saved hide becomes a local change:
     `stamp_pending_hide`, then a new rev with `restamp` + `vault.record_change` (as
     `resend_dependents`); entries not here are skipped. Then open asks for that machine
     with `from ≥ first` get `before_sequence = before`.
   - The push's view: open asks not sent, the pending declaration, pending send-backs (with
     their records from `AppliedChange`), and `mark_pushed(..., bundle)` after the write.
5. **Push and pull** — `apps/sync/services/transfer.py`:
   - `_push`: `resend` = records of own changes with `bundle ≥ from` of the pending
     declaration ∪ records of pending send-backs. A bundle is written when there are items,
     an ask to send, a declaration or a send-back. It carries `asks` and `gives_up =
     from`. After the write, one transaction: `mark_sent(ids, at, bundle=B)`; own changes
     with `from ≤ bundle < B` get `bundle = B`; declaration `declared_in = before = B`;
     send-backs `resent_in = B`; asks `asked_in = B`.
   - `_record_receipt`, peer bundle: if `gives_up` G, `give_up_received(machine, first=G,
     before=B)` first; save hides as today; then `note_ask(asks[own])` if present. Own
     bundle: `mark_sent(recovered, bundle=B)`; with `gives_up` G, own changes with `G ≤
     bundle < B` get `bundle = B` and a pending declaration gets `declared_in = before = B`.
   - `_pull_machine`, peer only: wherever it stops at number S (missing, unreadable, refused
     file, or a gap), open the machine's files above S in order, skipping any that fail;
     the first with `gives_up ≤ S` is received (`_record_receipt` gives up [G, B)) and the
     loop resumes after it. None found: the problem stays as recorded.
6. **Vault** — `SyncChange.bundle` (positive int, null, indexed: "the last own bundle that
   carried it"); `mark_sent(ids, *, at, bundle: int | None)` (no default; the push with no
   item passes None); a service setting `bundle` for own changes in a range.
7. **Admin and status** — `selectors.py`: `Problem` gains `ask_sequence: int | None` (the
   number for the button: other machines' `ASKABLE` problems only); with an open ask the
   message is "đã nhờ {machine} gửi lại từ gói {N}; chờ {machine} đồng bộ". A pending
   declaration adds W's line. `OtherMachine` gains `given_up`. `admin.py`: POST
   `ask-resend/` (machine and number in the body), PRIVATE only (`PermissionDenied`),
   confirmation page `sync/ask_resend_confirm.html` first, then `ask_resend`; refusal →
   `messages.error` with the fixed text. Button text: "Gói N đã mất hẳn: nhờ máy kia gửi
   lại". The page says: the other machine sends again, at its next sync, the current state
   of every record of bundle N and the ones after it; this machine then skips those
   numbers; a bundle that was only slow costs just a larger bundle; edits made here
   meanwhile become conflicts, never lost.

## Tests to write first (one line per rule)
- Bundle: v2 round trip with header fields; version 1 refused; each bad `gives_up`/`asks`
  refused; an item without `earlier_revs` or with a bad rev → `CannotApply`.
- Rule: rev here in `earlier_revs` applies (upsert, tombstone, absent-and-never-seen with
  base null); outside the history → conflict; a continued held conflict keeps the union;
  a held peer conflict retries once the rev here is in its history.
- Push: `earlier_revs` = chain revs; sent changes carry their bundle number; an own receipt
  stamps it; `recovered_ids` follows `earlier_revs`.
- R (desktop), laptop bundle 3 missing / damaged / refused, 4–5 present: the button →
  the next push holds `asks: {laptop: 3}`; laptop 6 with `gives_up: 3` and resend items
  → 3..5 given up, 6 applied, desktop equals the laptop's state; an edit made here
  meanwhile conflicts; 3 arriving late before the resend: no false conflict and a
  send-back follows; after: ignored.
- Second loss: resend 6 missing, 7 normal → still waiting, line shows the ask; ask again →
  laptop 8 `gives_up: 3` → recovered.
- W (desktop): laptop bundle with `asks: {desktop: N}` → pending declaration and its line;
  next push has `gives_up: N`, one item per record of own bundles ≥ N (base null, history
  including revs applied from the laptop) plus the unsent changes; their `bundle` = B;
  an ask above the highest number ignored; two asks merge to the lower.
- Send-back: pending row → next push carries the records, `resent_in` set.
- Hides: a given-up waiting bundle's hides → new local rev and outbox change, pushed; a
  refused bundle's valid items' hides saved at receipt and enforced.
- Restore (slice 6) from a backup before own resend B: B replays, the database equals the
  one before, no stray unsent change.
- `AppliedChange` written on apply, retry and "Lấy bản máy kia".
- Admin: button only on askable peer lines; PUBLIC → refused; confirm page; stale number
  refused. The canary stays green.

## Risks
- `_decide` is the most delicate code: add the `earlier` case and the held-conflict union
  only. A failing existing rule-table test is a finding to report, never to loosen.
- The pull scan opens later files while stuck: it must never receive a file other than
  the one with `gives_up ≤ S`, and must end (finite files).

## Owner can use
The button on a stuck line in admin → after both machines sync twice, sync goes on.

## Done when
- The tests above fail before and pass after; the full gate passes
  (`uv run python scripts/check.py`); `/migration-review` for the three migrations.
- Claude runs `/privacy-audit` and the `privacy-reviewer` agent in `/review` (hides, sync).
- Commits by part, English messages: format + rule (1–3, 6), give-up (4–5), admin (7).

## Review
Round 1 (2026-12-09). Gate green (9/9). Spec updated: Slice 8 → "Hides are never lost by
giving up", first bullet.

1. **Important** — `apps/sync/services/lost.py:57-76` (`_keep_hide`, called from
   `give_up_received` at `transfer.py:279-280`). Every saved hide of a waiting row given
   up came from a bundle in [G, B), so B always carries that entry; the new local rev K is
   outside the writer's history. Scenario: laptop 3 refused, 4 (waiting) hides E, ask,
   laptop 6 `gives_up: 3` with E's current hidden state → BOTH_EDITED conflict on the
   desktop, then on the laptop (R's push: base X, rev K). Same when a slow 3 with a hide
   lands in the same pull as 6. Fix: `give_up_received` takes the entity ids B carries
   (any operation; pass them from `_record_receipt`, e.g. `{(c["entity"], c["id"]) …}` of
   `opened.changes`). For an entry B carries: `stamp_pending_hide` only. For one it does
   not carry: the local change as today. Entries not here: skipped, as today.
2. **Important (privacy test rule: every combination)** — `tests/test_lost.py:236`. The
   one hide test has an empty resend, NSFW only, entry present. Parametrize over hide
   kind (NSFW / PRIVATE override) × entry present / absent × B carries the entry (as a
   PUBLIC-looking current state whose `earlier_revs` holds the rev here) / does not.
   Assert: hidden in `list_entries(mode=PUBLIC)` after B applies when carried and hidden
   there; no open conflict and no unsent change when carried; a local change pushed when
   not carried; absent → nothing written. Also one case where the owner edits E here
   while waiting: a conflict, and E stays hidden. Add the "slow 3 in the same pull as
   6, with a hide" case: no conflict.
3. **Nits** (fix in the same round):
   - `apply.py:457-460` `verified_hides`: check items with `written_ms=None`; a bad
     `created_at` must not drop the hides (`written_ms` plays no part in a hide).
   - `lost.py:19` `_ENTRY`: import `ENTRY_ENTITY` instead of a second copy.
   - `test_lost.py:95`: compare the whole record here with the resent `record`
     ("equals the laptop"), not the rev only.
   - `test_lost.py:172-174`: assert the status line text of the waiting ask too.
- Not to fix (recorded): a refused entry item's own hide is not taken (needs a privacy
  rule change; owner decides later); asking again keeps the lowest number (larger resend,
  correct).
