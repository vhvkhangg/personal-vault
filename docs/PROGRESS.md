# Progress

Single place for project state. Update at every step boundary; history lives in git,
decisions in the specs (`docs/modules/`) and plans (`docs/plans/`). Keep "Now" short: the
session-start hook prints it every time.

## Now
- **Phase 5, slice 7 — The open items of the slice 6 review** (`docs/roadmap.md`,
  `docs/modules/sync.md` → Slice 7), the restore bug first. Step: **implementing
  (Codex)**, plan `docs/plans/5-7-review-items.md`; then `/review` (Claude).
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
| 5 Sync (in progress) | outbox, bundle format + keys, push + pull, apply + conflict queue, resolve conflicts, backups + restore (`sync.md`) | slices 1–5 by 2026-12-02; slice 6 2026-12-09 |

Known limits: a credit with a trashed end keeps its old position number when others move
(order only, `people` slice 5).

## Next
- Phase 5: slice 8 (a bundle of the other machine lost for good), slice 9 (restoring
  past an own lost bundle), slice 10 (real run between the two machines), then the Phase 5 whole-code review (`docs/workflow.md` → Phase review).

## Owner actions
- [ ] For real sync (slice 10, not needed yet): add `PV_SYNC_DIR` (a folder inside
      Google Drive for desktop) to `.env` on both machines.
- [ ] Optional now: first real run (README → "First run on a machine"): create the
      account, set the PIN, open admin with it.

## Resume
After a usage-limit reset, say "tiếp tục" in the same session. In a new session run
`/resume` in Claude Code: it reads this file and git state, says whose turn it is, and
continues Claude's step or gives the words to type in Codex.
