# Personal Vault — guide for coding agents

Shared guide for every agent in this repo (Antigravity and Codex read it directly; Claude Code imports it
from `CLAUDE.md`). Single-user, local-first personal vault: fiction, film, people/accounts
(follow log), finance, feed, location, media, knowledge, collection, journal, music,
shopping, software, vocabulary, an Obsidian reader, and local RAG. The owner "vibe codes"
this project: agents write all the code, the owner decides. The project keeps growing as
the owner needs new features, so code must stay easy to understand, maintain and extend.

Stack: Django + django-ninja API on SQLite, React UI (later), RAG via local Ollama.
Runs natively (no Docker) on two Windows 11 machines; two-way sync through encrypted
change bundles in a Google Drive for desktop folder. Versions: `docs/tech-stack.md`.

## Roles (owner, 2026-12-21)
- **Claude Code** writes specs and plans, runs the implementer, reviews its work, runs the
  gate, commits and pushes, and keeps docs and the harness.
- The **implementer** writes tests, code and migrations for one plan in a throwaway copy: a
  separate headless Claude Code, or Antigravity CLI (Gemini); which one: `CLAUDE.md` → The loop.
  It never commits or pushes.
- **Codex CLI** (GPT-6.3-Astra) reviews, read-only: the diff of every slice, and the plan of a risky one (sync, restore, privacy,
  money) before any code. On a Business account with double quota since 2026-12-23 (owner): use it freely.
- The owner decides: approves specs and ask-first items. No prompts to copy between tools.
Steps: `docs/workflow.md` → Slice steps. Superpowers applies with the overrides there.

## Talking to the owner
- Reply in Vietnamese. Code, comments, commit messages and docs in English.
- Batch every question into one message, ranked by importance, each with a proposed
  default the owner can accept with "ok". (Overrides Superpowers' one-question-at-a-time.)
- Label claims: verified / inference / assumption / estimate. Say when unsure.
- Push back when a request or decision has a problem; do not agree for the sake of it.
- Explain technical terms briefly; the owner is not expected to read code.
- **Quality before time and tokens (owner, 2026-12-21)**: the owner has plenty of both and is
  strict only about quality and about getting what they asked for. Tokens go where they improve
  the result, never to waste (owner, 2026-12-24). They may not describe a wish
  exactly: ask about anything unclear, and suggest something better when there is.
  Easy to use, easy to understand, nothing to remember.
- **Technical choices are the agents' (owner, 2026-12-13)**: pick the option judged best
  and record why; ask the owner only what they will see or do, in plain words with an
  everyday example.
- **The owner's experience is part of done (owner, 2026-12-13)**, before the UI phase
  too: Vietnamese labels, help texts and messages, sensible defaults
  (`docs/workflow.md` → Definition of Done).
- **Next step**: end every run with what comes next and who does it; the owner is only
  asked for decisions and for things only they can do.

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
- `docs/adr/` — hard-to-reverse decisions only.

Rules (how to code) live in `.claude/rules/`. Claude Code loads them automatically; other
agents read the ones that apply **before editing**:
- always: `coding-principles.md` (SOLID, KISS, DRY, YAGNI, Clean Code, Clean
  Architecture, patterns) and `privacy.md` (what hides NSFW);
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
  (the canary scan, ~950 tests, which `--fast` skips: `uv run pytest -n auto backend/tests/canary`)
- Django commands (dev settings, dev data dir): `uv run python backend/manage.py <cmd>`
  (e.g. `makemigrations <app>`, `migrate`, `createsuperuser`, `shell`)
- Run for real (owner): `scripts\start.cmd` → `http://127.0.0.1:8765/admin/`
- Settings: `config.settings.prod` (real use), `dev` (default for manage.py), `test`.

## Hard rules
1. Privacy (`docs/privacy.md`, `.claude/rules/privacy.md`): every read goes through the
   module's selectors; if the privacy mode is unknown, treat it as PUBLIC. PUBLIC mode
   never shows, counts, suggests, links to or returns an NSFW entry in any endpoint, search,
   dedup check, dashboard, RAG answer or export. URLs carry UUIDs only, never titles.
2. Never log titles or content of records; log IDs only.
3. Never write to the Ideaverse vault. Never read or write the real app data dir or run
   with `config.settings.prod` (real use is the owner's, via `scripts\start.cmd`). To try the
   real app, run only `scripts\try.cmd`: the same launcher with its own data dir, sync folder
   and key store entry, synthetic data only (owner, 2026-12-24, until the UI is finished).
   Never put real owner data in tests, fixtures, docs or commits.
4. IDs are UUIDv7. All writes go through the module's service functions (they record the
   sync outbox for every synced record); API handlers, admin actions and other modules never write models directly.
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

## The other agents' part
- Implementer: skills `implement-plan` and `fix-review` in `.agents/skills/`; they say what
  works in the copy and when to stop. Started only by `scripts/implement.py`.
- Codex: settings in `.codex/config.toml` (read-only sandbox, `guard_paths` hook).
- Neither edits specs, docs or the harness; they report what is wrong instead. When a
  guard refuses, stop and report; never work around it.

## Versions
Choose the newest stable release; stability comes first. Check versions from the official
source (PyPI, npm, vendor site), never from memory; avoid releases younger than 1 week
(owner, 2026-12-21) when an older patch exists, except a security fix. Record version, reason and date in `docs/tech-stack.md`.

## Anti-bloat (lessons from the previous project)
- No status banners, handoff documents, review-round counters or "FROZEN" labels.
  Project state lives only in `docs/PROGRESS.md`; history lives in git.
- One fact in one place; link instead of copying. Keep `docs/` around 30 files or fewer.
- ADRs only for decisions that are hard to reverse, one page max.
- Every slice ends with something the owner can use (at least through Django admin).

## Report when done
In Vietnamese, at most 10 lines: what changed, test results, remaining risks and the next
step. The implementer answers with the structured report its skills describe.
