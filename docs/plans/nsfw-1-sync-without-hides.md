# N1 — Sync without hides

**Goal.** Remove everything that hides a record before its change applies, and everything that keeps a hide when a
version is chosen or a bundle is given up. Sensitivity (`nsfw`, `sensitivity_override`, `Media.is_private`) becomes a
field like any other in sync. Mostly deletion. PUBLIC/PRIVATE itself, its filter and the canary do not change here (N2, N3).

**Read first.** `docs/plans/nsfw-only.md`; `docs/modules/sync.md` → Slice 4 "One item: the rule", Slice 5 "One resolution:
the rule", Slice 6 "Catching up after a restore", Slice 7 "Files after a gap", Slice 8, Slice 9. The specs already describe
the result: where code or a test disagrees about hides, the spec wins. Anything else that seems to need a rule change: stop
and report.

**Rule to keep in mind.** Same rev = same content. Nothing changes a synced row here without a new rev, except applying
or choosing the other machine's version (which brings its own rev or gets a new one).

## Remove
- `vault/hide_guards.py`, `vault/record_hides.py`, `media/record_hides.py`, and their registrations in `sync/apps.py` and `media/apps.py`
  (`SyncConfig.ready` goes; the media hooks registration stays).
- `vault/replica.py`: `_sensitivity_there` and its trial write (with `_TrialDone` when nothing else uses it), `hide_as_there`, `is_hideable`,
  `received_hide`, `confirmed_received_hide`, `apply_hide`, `stamp_pending_hide`, `hide_entry`. `write_chosen(prepared, *, rev)`
  only sets the rev and calls `write_received`.
- `vault/services/entries.py`: `UnhideWaitsForHide` and its check; `media`: `MediaUnhideWaitsForHide` and its check; their handling in `vault/admin_kit.py` and
  `media/admin.py`. `admin_kit.record_token`: id and `rev` only (drop `_TOKEN_HIDE_FIELDS`).
- `sync/models.py`: `hide_key`, `parse_hide_key`, `merge_hides`, `ReceivedBundle.pending_hides`, `.taken_hides`, `SeenBundle.hides`, `.replaced`.
  `sync/selectors.py`: `pending_record_hide`, `waiting_hides`.
- `sync/services/lost.py`: `apply_taken_hides`, `_has_provisional_hide`, `_record_hide_change`, `settle_taken_hides`, `finish_own_give_up`
  (its caller calls `declare_give_up(first, asked_at=None)`); `give_up_received` returns nothing.
- `sync/services/apply.py`: `verified_hides`, `verified_own_hides`, `_checked_changes`, `_settle_bundle_hides`, `_hide_from_waiting` (and `scanned`),
  `enforce_pending_hides`, `_hide_rank`, `bundle_hides`, every `hide_as_there` / `hide_entry` call.
- `sync/services/transfer.py`: `read_ahead_others`, `_read_ahead_machine`, `_read_ahead_after`, and the `_save_seen` calls outside the scan
  after a gap. `services/push.py` and `pull` no longer call the read-ahead.
- `sync/services/resolve.py`: `_keep_hidden`, the `hidden_here` argument, the `enforce_pending_hides` call.

## Keep, simplified
- `_decide`: an incoming version our own later edits descend from is `STALE` whoever sent it, also when it carries NSFW.
- `_merge_same_held_own`: still merges `earlier_revs` and the base; no longer compares hides.
- `_preserve_held_successor`: still keeps the held revision's slot; writes nothing on the record.
- `_apply_bundle_with`: a peer change that meets a slot held by an own change it does not continue is skipped, nothing else.
- `SeenBundle` (`machine`, `sequence`, `digest`, `gives_up`): written only while looking past a gap for the bundle that gives it up; an unchanged
  file is not opened again unless its `gives_up` may close the gap; still counts for the GAP problem when its file vanished. Receiving
  bundle n deletes that machine's rows with `sequence <= n` in the receipt transaction (this replaces the two deletes of today).
- A give-up while bundles of the range wait still applies what it can first (`apply_received`, `tried_waiting`), then closes the range.
- One migration `sync/0020`: drops the two `ReceivedBundle` columns and the two `SeenBundle` columns, reversible (defaults come back empty). No other migration.

## Tests first (one per rule; two test machines as in `laptop.py`)
1. Both edited, theirs is NSFW / PRIVATE override: the record here is unchanged (fields and rev) while the conflict is open; PUBLIC → each
   other state and back, × each choice: both machines end with exactly the chosen version, `nsfw` and override included.
2. The same for an image's `is_private` with `is_primary`: "Lấy bản máy kia" takes both as they are there; "Giữ bản máy này" keeps both.
3. Deleted there, edited here: the entry and its image stay visible while the conflict waits; kept here: they come back on the other machine with
   the sensitivity and main picture they have here. Deleted here, edited there and taken: exactly their version, no PRIVATE override added.
4. A bundle that waits (refused item; behind a gap; other machine's identity file damaged) changes no row here; a local change of sensitivity,
   toward showing too, is accepted meanwhile, and the bundle applies or conflicts by the rule table later.
5. A peer version that our later unsent edit descends from is skipped even when it is NSFW; no conflict; our version travels.
6. Give-up with "send again": an NSFW mark in a given-up bundle arrives with the resend as a normal change; a local edit made meanwhile gives one
   conflict; no outbox change is written here by receiving, giving up or applying (count `SyncChange`).
7. `restore_backup --give-up`: a mark in a readable given-up own file is not taken by itself; it comes back when the other machine had it. A normal
   restore replays an own bundle holding an NSFW mark: the entry is NSFW after it, with no new outbox change.
8. Files after a gap: the second pull opens no unchanged file; a changed one is opened again; the closing bundle is found; a vanished one keeps the
   GAP problem; receiving clears the rows; nothing is opened ahead when there is no gap.
9. Migration 0020 forward and back with rows present: receipts and seen rows survive.
10. The form token: a record changed by an applied bundle since the page opened is refused as today.

Existing tests: delete those whose only subject is a removed rule (most of `test_hide_early.py`, whose gap tests move to
`test_pull.py`; the hide tests of `test_apply`, `test_lost`, `test_resolve`, `test_restore`, `test_fresh_numbers`, `test_services`, `test_rules`, `test_fiction_admin`,
`test_entry_chunks`). A test that also checks something else (order, slots, no false conflict, nothing lost, numbers, crashes) stays,
with the hide replaced by an ordinary edit such as the rating. **List every deleted test in the report with the rule it tested**, and
every kept one whose expectation changed. Update `ALLOWED_NAMES` in `test_architecture.py`, the import-linter
exceptions in `pyproject.toml` that no longer match an import (only remove lines), `test_migrations.py`, `test_owner_text.py`.

## Checks to run
`uv run pytest -q -n auto backend/apps/sync`, the same for `backend/apps/vault backend/apps/media backend/apps/fiction backend/apps/assistant`, `backend/tests` without the canary, then
`uv run python scripts/check.py --fast`. The canary runs in the gate afterwards.

## Approved ask-first items (owner, 2026-12-22)
The privacy rule change in sync, dropping the four columns, no early hide in the bundle rules. The bundle and backup formats do
not change in N1. No dependency.

## Done when
`grep -rniE "pending_hide|taken_hide|record_hide|hide_guard|verified_.*hides|hide_entry|hide_as_there"` over `backend` finds only old migrations and their
tests; the tests above pass; no log line or message shows more than ids and numbers. The owner sees: a conflict page whose two buttons give
exactly the version chosen, and no "đang chờ lệnh ẩn" refusal any more.
