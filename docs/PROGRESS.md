# Progress

Single place for project state. Update at every step boundary; history lives in git,
decisions in the specs (`docs/modules/`) and plans (`docs/plans/`). Keep "Now" short: the
session-start hook prints it every time.

## Now
- **Phase 5, slice 6 — Backups and restore.** Owner approved the design (2026-12-08):
  restore replays this machine's own newer bundles; both machines back up, 14 days with
  a backup + 12 monthly, old copies deleted after the new one is checked; daily through
  the 15-minute timer, a button and a command; restore by command with the app stopped,
  the current database moved aside; clearing old sync bundles and media deferred.
  Spec and plan in `docs/plans/5-6-backup.md`. Review round 1: 5 important findings
  (catching up after a restore, pruning); spec corrected. Step: **fixes (Codex)**.
- Working rules: Claude writes specs and plans and reviews, Codex implements (owner,
  2026-12-08, `docs/workflow.md`); each slice starts in a fresh session with `/resume`.
- Gate: ~5.5 min on the desktop (16 cores, `pytest -n auto`, measured 2026-12-01).

## Done
| Phase | Slices (specs; old plans in git history) | Finished |
|:-|:-|:-|
| 0 Analysis and decisions | — | 2026-11-24 |
| 1 Repo, harness, docs, skeleton | — | 2026-11-25 |
| 2 Privacy foundation | login, privacy mode, entry core + canary, names + dedup, tags, trash, search, reference data (`users.md`, `vault.md`); phase review 3 rounds | 2026-11-26 |
| 3 Fiction and film | Work + fiction, film, portability export (`fiction.md`, `film.md`, `portability.md`); phase review 2 rounds | 2026-11-26 |
| 4 People and accounts | person + relationship, accounts + platforms, follow log, quick check, credits (`people.md`) | 2026-11-30 |
| 5 Sync (in progress) | outbox, bundle format + keys, push + pull, apply + conflict queue, resolve conflicts (`sync.md`) | slices 1–5 by 2026-12-02 |

Known limits: a credit with a trashed end keeps its old position number when others move
(order only, `people` slice 5).

## Next
- Phase 5: slice 6 (backups), slice 7 (real run between the two machines), then the
  Phase 5 whole-code review (`docs/workflow.md` → Phase review).

## Owner actions
- [ ] For real sync (slice 7, not needed yet): add `PV_SYNC_DIR` (a folder inside
      Google Drive for desktop) to `.env` on both machines.
- [ ] Optional now: first real run (README → "First run on a machine"): create the
      account, set the PIN, open admin with it.

## Resume
After a usage-limit reset, say "tiếp tục" in the same session. In a new session run
`/resume` in Claude Code: it reads this file and git state, says whose turn it is, and
continues Claude's step or gives the words to type in Codex.
