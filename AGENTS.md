# Personal Vault — guide for coding agents

Shared guide for every agent in this repo (Codex reads it directly; Claude Code imports it
from `CLAUDE.md`). Single-user, local-first personal vault: fiction, film, people/accounts
(follow log), finance, feed, location, media, knowledge, collection, journal, music,
shopping, software, vocabulary, an Obsidian reader, and local RAG. The owner "vibe codes"
this project: agents write all the code, the owner decides. The project keeps growing as
the owner needs new features, so code must stay easy to understand, maintain and extend.

Stack: Django + django-ninja API on SQLite, React UI (later), RAG via local Ollama.
Runs natively (no Docker) on two Windows 11 machines; two-way sync through encrypted
change bundles in a Google Drive for desktop folder. Versions: `docs/tech-stack.md`.

## Roles (owner, 2026-12-08)
- **Claude Code** writes specs and plans, reviews, and keeps docs and the harness.
- **Codex** implements plans: tests, code, migrations, the gate, commits.
- The owner decides and passes work between them. Both run Superpowers with the overrides
  in `docs/workflow.md`. Steps and hand-offs: `docs/workflow.md` → Slice steps.

## Talking to the owner
- Reply in Vietnamese. Code, comments, commit messages and docs in English.
- Batch every question into one message, ranked by importance, each with a proposed
  default the owner can accept with "ok". (Overrides Superpowers' one-question-at-a-time.)
- Label claims: verified / inference / assumption / estimate. Say when unsure.
- Push back when a request or decision has a problem; do not agree for the sake of it.
- Explain technical terms briefly; the owner is not expected to read code.
- **End every run with the next step**: who does it (owner, Claude or Codex) and the exact
  words to type, for example "Mở Codex và gõ: làm theo `docs/plans/5-6-backup.md`".

## Where things are (read on demand, never all at once)
Docs (what and why):
- `docs/PROGRESS.md` — current phase, slice, step, next action. Read first when resuming.
- `docs/PROJECT-BRIEF.md` — requirements and owner decisions (source of truth).
- `docs/roadmap.md` — phases and slices · `docs/glossary.md` — Vietnamese ↔ English terms.
- `docs/architecture.md` · `docs/data-model.md` · `docs/privacy.md` · `docs/sync-backup.md`
- `docs/tech-stack.md` — pinned versions, why, date checked.
- `docs/workflow.md` — slice steps, roles, review, git, Definition of Done, ask-first list.
- `docs/adding-a-module.md` — recipe for a new module.
- `docs/modules/<module>.md` — module spec · `docs/plans/` — one plan per slice.
- `docs/adr/` — hard-to-reverse decisions only · `docs/diagrams/` — Archify diagrams.

Rules (how to code) live in `.claude/rules/`. Claude Code loads them automatically; other
agents read the ones that apply **before editing**:
- always: `coding-principles.md` (SOLID, KISS, DRY, YAGNI, Clean Code, Clean
  Architecture, patterns) and `privacy.md` (PUBLIC/PRIVATE implementation rules);
- `backend.md` for `backend/**` · `testing.md` for tests · `docs.md` for docs;
- `frontend.md` for `frontend/**` (added in the UI phase).

Checklists any agent may follow: `.claude/skills/check/SKILL.md` (the gate),
`.claude/skills/migration-review/SKILL.md` (any change under `migrations/`),
`.claude/skills/version-check/SKILL.md` (adding or upgrading a dependency).

## Environment
- Windows 11; shells are PowerShell and Git Bash.
- Use `pathlib`, UTF-8 everywhere, Unicode NFC for Vietnamese text. Keep repo paths short
  (Windows path-length limits broke the previous repo's checkout).
- App data (DB, media cache, keys) lives in `%LOCALAPPDATA%\PersonalVault`, never in the repo.
  Development uses `%LOCALAPPDATA%\PersonalVault-dev`; tests use a temp dir.
- Ideaverse vault: path from `IDEAVERSE_PATH` in `.env` (default
  `%USERPROFILE%\Downloads\Ideaverse`). Read-only for the app and for agents.
- The laptop has no GPU; the desktop has an RTX 2070 (8 GB). RAG must work on both.

## Commands
`uv run python scripts/check.py` is the single gate before reporting anything as done
(format, lint, types, import contracts, migrations, Django checks, tests, coverage,
dependency audit). Prints only failures. `--fast` for quick loops, `--only <step>`.
- Install / update the environment: `uv sync`
- Run one test file: `uv run pytest backend/apps/vault/tests/test_entry.py`
  (the canary scan is ~470 tests: `uv run pytest -n auto backend/tests/canary`)
- Django commands (dev settings, dev data dir): `uv run python backend/manage.py <cmd>`
  (e.g. `makemigrations <app>`, `migrate`, `createsuperuser`, `shell`)
- Run for real (owner): `scripts\start.cmd` → `http://127.0.0.1:8765/admin/`
- Settings: `config.settings.prod` (real use), `dev` (default for manage.py), `test`.

## Hard rules
1. Privacy (`docs/privacy.md`, `.claude/rules/privacy.md`): every read goes through the
   module's selectors; if the privacy mode is unknown, treat it as PUBLIC. PUBLIC mode
   never shows, counts, suggests, links to or returns PRIVATE data in any endpoint, search,
   dedup check, dashboard, RAG answer or export. URLs carry UUIDs only, never titles.
2. Never log titles or content of PRIVATE records; log IDs only.
3. Never write to the Ideaverse vault. Never read or write the real app data dir or run
   with `config.settings.prod` (real use is the owner's, via `scripts\start.cmd`).
   Never put real owner data in tests, fixtures, docs or commits.
4. IDs are UUIDv7. All writes go through the module's service functions (they record the
   sync outbox); API handlers, admin actions and other modules never write models directly.
5. Never commit secrets (`.env`, passphrase, tokens, keys).
6. Ask the owner first before: adding a dependency, changing privacy rules or the sync
   format, a destructive or data migration, deleting data, sending data to an external
   service, force-push or history rewrite, a major version upgrade, changing the folder
   structure or a Django app label.

## Code quality
Follow `.claude/rules/coding-principles.md`. In short: correctness and safety first, then
clarity, then ease of change, then brevity. Apply principles where they remove a real
problem, never as ceremony. Each Django app is layered `api → services/selectors →
models`, with external systems behind small adapters; `import-linter` enforces the
dependency rules. Name the pattern when you use one.

### Simplest complete change (adapted from Ponytail, MIT)
Before writing code, read the code it touches, then stop at the first rung that works:
1. Does it need to exist? Skip what nobody asked for; name it in one line.
2. Already in this codebase? Reuse it the way the surrounding code does.
3. Standard library, Django or platform feature? Use it.
4. An installed dependency? Use it. Never add a dependency for a few lines.
5. Otherwise write the minimum code that fully works, including callers and tests.
Never cut: validation at trust boundaries, error handling that prevents data loss,
security, privacy filtering, accessibility, or anything the owner asked for.

## Implementing a plan (Codex)
The plan in `docs/plans/` and the spec it links are the whole task.
1. Read `docs/PROGRESS.md`, the plan, the spec sections it links, and the rules for the
   files you will touch. Nothing else unless the code you touch needs it.
2. **Tests first** for every rule the plan lists; run them and see them fail for the
   right reason. Synthetic data only (`.claude/rules/testing.md`).
3. Implement the simplest complete change. Stop and ask the owner when the plan or spec
   does not settle something that changes behaviour, or when a step is on the ask-first
   list (hard rule 6). Never edit the spec or rewrite the plan; say what is wrong instead.
4. `uv run python scripts/check.py` until green; follow the migration checklist when
   migrations change.
5. Small Conventional Commits after each green step; push when the full gate is green.
   Tick the step in `docs/PROGRESS.md` in the same commit.
6. Report (below); the next step is the owner typing `/review` in Claude Code.

**Fixing review findings**: the plan's `## Review` section lists them. Fix every blocker
and important finding (nits only if trivial), add a test for each behaviour fix, run the
gate, commit, push, and write `fixed in <commit>` after each finding you fixed. Next step:
`/review` in Claude Code again.

## Versions
Choose the newest stable release; stability comes first. Check versions from the official
source (PyPI, npm, vendor site), never from memory; avoid releases younger than ~2 weeks
when an older patch exists. Record version, reason and date in `docs/tech-stack.md`.

## Anti-bloat (lessons from the previous project)
- No status banners, handoff documents, review-round counters or "FROZEN" labels.
  Project state lives only in `docs/PROGRESS.md`; history lives in git.
- One fact in one place; link instead of copying. Keep `docs/` around 30 files or fewer.
- ADRs only for decisions that are hard to reverse, one page max.
- Every slice ends with something the owner can use (at least through Django admin).

## Report when done
At most 10 lines, in Vietnamese: what changed, test results, remaining risks, and the
next step (who, and what to type).
