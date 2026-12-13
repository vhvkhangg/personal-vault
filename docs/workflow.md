# Workflow

How work is done in this repo. Summary and roles in [AGENTS.md](../AGENTS.md); owner
decisions in [PROJECT-BRIEF.md §11](PROJECT-BRIEF.md). Superpowers (installed in Claude
Code and in Codex) is the process engine with three overrides: questions are batched,
work happens on `main`, plans and specs live in `docs/plans/` and `docs/modules/`.

## Roles (owner, 2026-12-08)

Claude Code writes specs and plans, reviews, and keeps docs and the harness. Codex
implements. The owner approves and passes work between them: Claude ends each run with
the next step and, when it is Codex's, the prompt to paste; Codex ends with its report,
which the owner pastes into Claude Code for review. Each slice starts in a fresh session.

## Slice steps

| # | Step | Who | Start with |
|:-|:-|:-|:-|
| 1 | **Spec** in `docs/modules/<module>.md` → owner approves | Claude | `/slice <module> <slice>` |
| 2 | **Plan** in `docs/plans/<phase>-<slice>.md` for Codex; commit, push | Claude | (same run) |
| 3 | **Tests first** for business and privacy rules, then **implement**, gate green, commit (no push) | Codex | "làm theo `docs/plans/<plan>.md`" |
| 4 | **Review**: gate, `code-reviewer`, `privacy-reviewer` when the diff touches selectors, API, search, export, sync or RAG; findings into the plan's `## Review` | Claude | paste Codex's report, or `/review` |
| 5 | **Fix** findings, gate green, commit (no push) | Codex | "sửa theo mục Review trong `docs/plans/<plan>.md`" |
| 6 | Repeat 4–5 until no blocker or important remains (max 3 rounds, then the owner) | | |
| 7 | **Close**: spec, docs, diagrams, `docs/PROGRESS.md`; delete the plan (git keeps it) | Claude | (end of the clean `/review`) |

Each slice ends with something the owner can use, at least through Django admin.

## Questions to the owner

One message, all questions, ranked by importance, each with a proposed default the owner
can accept with "ok". Claims are labelled verified / inference / assumption / estimate.

## Review protocol

- Reviewers get only: the diff, the slice spec and plan paths, `AGENTS.md` and rules
  (they read them), and the check command. Never the author's reasoning, chat history, real data or
  secrets. Reviewers are read-only (Read, Grep, Glob).
- Severity: **blocker** (wrong result, data loss, security or privacy hole),
  **important** (will cause bugs or breaks a project rule), **nit**.
- Fix blockers and important findings, then re-review. Stop when none remain. After
  3 rounds, ask the owner. Nits are listed once and never looped on.

## Phase review (owner decision, 2026-11-25)

Slice reviews see one change at a time; a phase review looks at the whole code as it
stands, to catch problems that sit between slices. It runs at the end of **Phase 2**
(privacy foundation) and then every three phases: after **Phase 5** (sync), **Phase 8**
(Reader and RAG) and **Phase 10**. Both reviewers (`code-reviewer`, `privacy-reviewer`)
get the whole backend, the specs and the check command; the same severity and 3-round
rules apply. Findings are fixed before the next phase starts.

## Git

- Work on `main`. A branch only for risky changes (large migration, sync format).
- Conventional Commits 1.0 in English, small commits: `feat(vault): …`,
  `fix(users): …`, `docs: …`, `chore(harness): …`, `test(…)`, `refactor(…)`.
- Commit after every green step. Codex commits code and never pushes; Claude commits
  specs, plans, reviews and docs, and pushes everything once its own gate run in
  `/review` is green (owner, 2026-12-08). CI repeats the gate on
  GitHub Actions (`windows-latest`).
- Never force-push or rewrite history without the owner.

## Definition of Done

- [ ] `/check` green and CI green.
- [ ] Tests for the slice's business and privacy rules, including the canary scan when
      the slice touches data.
- [ ] The owner's experience (owner, 2026-12-13): what the owner sees and types reads
      well in Vietnamese (labels, help texts with an example, messages), with sensible
      defaults and order and no dead end, in admin and commands alike. A gap here is an
      **important** review finding.
- [ ] Review has no blocker or important findings.
- [ ] Spec, docs and diagrams updated; `docs/PROGRESS.md` updated.
- [ ] No secret or real data in the diff; committed and pushed.

## Ask the owner first

Adding a dependency or tool, plugin or MCP; changing privacy rules or the sync format;
a destructive or data migration; deleting data; sending data to an external service;
force-push or history rewrite; a major version upgrade; changing the folder structure or
a Django app label.

## Saving tokens and resuming

- Read docs on demand; never load all of `docs/`. Use a subagent for wide searches.
- Commands print only failures (`check.py` does this).
- Compact context at slice boundaries; the `pre_compact` hook lists what must survive.
- `docs/PROGRESS.md` is updated at every step boundary and each green step is committed,
  so `/resume` (or "tiếp tục" in the same session) picks up cleanly. Its "Now" section
  stays short (one line per finished slice): the session-start hook prints it every time.

## Report when done

At most 10 lines, in Vietnamese: what changed, test results, remaining risks, and the
next step: who does it (owner, Claude or Codex) and the exact words to type.
