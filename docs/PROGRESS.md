# Progress

Single place for project state. Update at every step boundary; history lives in git.

## Now
- Phase 0 (analysis and decisions): **done** on 2026-11-24.
- Phase 1: steps 1, 3, 4, 5 done and committed locally; `/check` green (9/9).
- Step 6: review rounds 1–3 done; round-3 findings (guard hook: multi-line scripts,
  commit-message stripping scope, search roots) fixed without a 4th round. Pushed to
  GitHub `vhvkhangg/personal-vault`; waiting to confirm CI green on `windows-latest`.
- Owner approved the 10 privacy-design additions on 2026-11-25; they are written into
  `docs/privacy.md`, `.claude/rules/privacy.md`, CLAUDE.md hard rule 3 and the Phase 2
  slices in `docs/roadmap.md`.

## Phase 1 — repo, harness, docs, runnable skeleton
Each step: ask before installing anything; commit after each green step.
Owner approved on 2026-11-25: uv 0.13.7, Python 3.14.10, Git 2.56.1, global longpaths,
owner-created GitHub repo + HTTPS push, Archify v3.2.0 copied into `.claude/skills/`,
Context7 as remote HTTP MCP without key, CI on push to `main`.
1. [x] Tools installed and recorded in `docs/tech-stack.md`.
2. [~] `git init`, `.gitignore`, `.gitattributes`, brief moved to `docs/` (done);
       owner creates the private GitHub repo `personal-vault`; first push.
3. [x] Harness: `.claude/settings.json` (permissions, hooks), `.claude/rules/`,
       `.claude/skills/`, `.claude/agents/`, `.claude/hooks/` per brief §11.1–11.2.
       Install Archify and Context7.
4. [x] Docs: architecture, data-model, privacy, sync-backup, workflow, adding-a-module,
       roadmap (phases split into slices), glossary, ADRs for brief §10.1 decisions 1–7,
       first Archify diagrams (system context, module dependencies).
5. [x] Skeleton: Django project (`backend/config`), custom user model in `users`,
       `vault.Entry` base with UUIDv7, `scripts/check.py`, GitHub Actions CI.
       Fill the Commands section of `CLAUDE.md`.
6. [ ] Independent review of the whole Phase 1 output; `/check` and CI green; commit, push.

## Resume
After a usage-limit reset, say "tiếp tục" in the same session. In a new session run
`/resume` (after Phase 1) or: read `CLAUDE.md` and this file, check `git status` and
`git log -5`, then continue the first unchecked step.
