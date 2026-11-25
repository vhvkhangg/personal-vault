# Progress

Single place for project state. Update at every step boundary; history lives in git.

## Now
- Phase 0 (analysis and decisions): **done** on 2026-11-24.
- Phase 1 (repo, harness, docs, skeleton): **done** on 2026-11-25. `/check` green
  locally and CI green on `windows-latest` (commit `197da32`). Three review rounds; the
  owner approved the 10 privacy-design additions now in `docs/privacy.md`.
- Phase 2, slice 1 **Login**: **done** on 2026-11-25 (single account, 5 failures →
  15-minute lock, login API). Code + privacy review: 2 rounds, no blocker or important
  left. Spec `docs/modules/users.md`, plan `docs/plans/2-1-login.md`.
- Phase 2, slice 2 **Privacy mode**: spec written in `docs/modules/users.md` (Slice 2);
  approved; plan `docs/plans/2-2-privacy-mode.md`. Implemented, committed locally, NOT
  pushed. Review round 1 fixed. Owner tightened PIN change: needs PRIVATE; forgotten PIN →
  `manage.py reset_pin` (done, tested). Privacy review round 2 left 2 important findings
  to fix next: (a) add `<link rel="icon" href="data:,">` in admin/base_site.html (outside
  the idle-guard block) so favicon requests do not refresh the timer, and treat 404s as
  passive; (b) idle guard: on focus/visibilitychange fetch status (passive header) and
  leave if not PRIVATE, so Khóa clears other tabs. Nits: ignore untrusted/repeat keys,
  trailing ping in check(). Then: update spec Slice 2 (PIN change rule, reset_pin),
  README "Forgot the PIN", `/check`, push, CI.

## Owner actions
- [ ] Optional now: create the account and sign in (README → "First run on a machine").
      Admin shows no vault data yet; admin gating by PIN arrives in slice 2.

## Phase 1 — repo, harness, docs, runnable skeleton (done)
1. [x] Tools installed and recorded in `docs/tech-stack.md`.
2. [x] Git repo, ignore/attribute files, brief in `docs/`, GitHub repo
       `vhvkhangg/personal-vault` (private), pushed.
3. [x] Harness: settings, rules, skills, agents, hooks; Archify v3.2.0; Context7.
4. [x] Docs, ADR-0001..0007, Archify diagrams (system context, module dependencies).
5. [x] Django skeleton, `scripts/check.py`, GitHub Actions CI, CLAUDE.md commands.
6. [x] Independent review (code + privacy, 3 rounds), `/check` and CI green.

## Resume
After a usage-limit reset, say "tiếp tục" in the same session. In a new session run
`/resume`: it reads `CLAUDE.md` and this file, checks `git status` and `git log -5`,
then continues the first unchecked step.
