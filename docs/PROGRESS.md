# Progress

Single place for project state. Update at every step boundary; history lives in git.

## Now
- Phase 0 (analysis and decisions): **done** on 2026-11-24.
- Phase 1 (repo, harness, docs, skeleton): **done** on 2026-11-25. `/check` green
  locally and CI green on `windows-latest` (commit `197da32`). Three review rounds; the
  owner approved the 10 privacy-design additions now in `docs/privacy.md`.
- Next: Phase 2, slice 1 **Login** (`docs/roadmap.md`). Start with `/slice users login`:
  spec in `docs/modules/users.md` → owner approval → plan → tests first.

## Owner actions
- [ ] Turn on Dependabot alerts in the GitHub repo settings (brief §12).
- [ ] Restart the Claude app if hooks report `uv` missing (uv moved in PATH after the
      upgrade; the hook falls back to `python` meanwhile).
- [ ] First real run when Phase 2 login is done: README → "First run on a machine".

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
