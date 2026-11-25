# Progress

Single place for project state. Update at every step boundary; history lives in git.

## Now
- Phase 0 (analysis and decisions): **done** on 2026-11-24.
- Phase 1: steps 1, 3, 4, 5 done and committed locally; `/check` green (9/9).
- Step 6: review round 1 fixed (guard hook hardening, API auth by default); round 2
  running.
- Waiting for the owner: create the private GitHub repo `personal-vault` (step 2 push);
  decide the privacy-design additions below (they change privacy rules).

## Pending owner decisions (from the Phase 1 privacy review)
Proposed additions to `docs/privacy.md` and the Phase 2 slices; none is code yet.
1. Django admin (the only UI until Phase 9) works only in PRIVATE mode; in PUBLIC mode
   it redirects to the PIN screen. Avoids a mode-aware admin for every model.
2. PRIVATE ends when the app process restarts; only user actions refresh the 10-minute
   timer (polling does not).
3. No names in URL path, query string or page title; search/dedup terms go in POST
   bodies; `Cache-Control: no-store` on logged-in pages; `autocomplete="off"` on name
   and search inputs; UI blanks the page when the lock fires (Phase 9).
4. Derived data (search rows, RAG chunks, exports, backlinks, counts) takes the most
   restrictive sensitivity of every record it draws from; a link row is visible only
   if both ends are.
5. Writes and options in PUBLIC mode: an id that is hidden gives the same 404 as a
   missing id; `include_private` works only in PRIVATE mode; constraint errors give the
   fixed private-entry message.
6. Fail-closed for non-Entry sources: unknown Reader folder, unknown entry kind from a
   newer machine, fuzzy dedup hit on PRIVATE ("may duplicate a private entry"), media
   served only through a mode-aware view.
7. Sync, backup and indexing read through an internal scope in `vault` that `api` and
   `admin` cannot import; sync apply goes through services (re-flags search and RAG);
   conflicts involving PRIVATE versions are hidden in PUBLIC mode.
8. Canary test made stronger: canary injected automatically into PRIVATE records, also
   scan for PRIVATE UUIDs, compare PUBLIC responses with and without PRIVATE fixtures,
   check headers and logs, run under no/garbage/expired sessions; built in Phase 2
   slice 3 instead of slice 4.
9. Model `__str__` returns the id only for every Entry and child model (test-enforced);
   display names come from selectors.
10. CLAUDE.md hard rule 3 becomes "never read or write" the real data dir (the hook
    already asks before reads).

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
