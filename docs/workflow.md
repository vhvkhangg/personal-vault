# Workflow

How work is done in this repo. Summary and roles in [AGENTS.md](../AGENTS.md); owner
decisions in [PROJECT-BRIEF.md §11](PROJECT-BRIEF.md). Work happens on `main`; plans and specs
live in `docs/plans/` and `docs/modules/`.

## Slice steps

| # | Step | Who | How |
|:-|:-|:-|:-|
| 1 | **Spec** in `docs/modules/<module>.md` → owner approves | Claude | `/slice <module> <slice>` |
| 2 | **Plan** in `docs/plans/<phase>-<slice>.md`; a fresh `code-reviewer` checks it against the code when it touches sync, restore, privacy or money; local commit | Claude | (same run) |
| 3 | **Tests first** for business and privacy rules, then the code, with focused checks | Implementer | `/implement` → `implement.py start` |
| 4 | **Review** the diff: `code-reviewer`, `privacy-reviewer` when owner data is involved, a second `code-reviewer` for sync, restore, privacy or money | Claude | `/review` |
| 5 | **Fix** the findings, same conversation; back to 4. As many rounds as it takes | Implementer | `implement.py continue` |
| 6 | **Gate**, from Claude's own read of the diff on, beside the reviewers; green on the final patch, then apply, commit, push | Claude | `implement.py check`, `apply` |
| 7 | **Close**: spec, docs, diagrams, `docs/PROGRESS.md`; delete the plan (git keeps it); in the same commit as the code | Claude | (end of `/review`) |

Claude runs steps 2–7 without the owner (owner, 2026-12-21). Each slice ends with
something the owner can use, at least through Django admin.

## How the implementer is fenced in

- `scripts/implement.py` gives it a throwaway clone in `~/pv-agent/repo`, without a remote.
  Which program writes: [CLAUDE.md](../CLAUDE.md) → The loop.
- **Antigravity** runs with its Windows sandbox on: commands see only that folder, no
  network, no local sockets (tested 2026-12-21).
  `.claude/hooks/implementer_guard.py` covers its file tools and refuses to leave the
  sandbox, unknown tools, `.env`, docs and the harness.
- **Claude Code** has no sandbox on native Windows (official docs, 2026-12-22), so its fence
  is weaker: it stops mistakes, not malice, because the tests run code it wrote with the
  owner's rights. It is started headless without the owner's or the project's settings,
  plugins, skills or MCP servers. `.claude/hooks/claude_implementer_guard.py` allows a short
  list of commands and files inside the clone, nothing else; every data folder in its
  environment points into the clone, and the key store and secrets are taken out. The guard
  also holds back a `done` until tests ran after the last edit and the light checks pass.
- The script proves the barriers with a real run before the first job of every new version
  of the program or the guards, and refuses to go on if they do not hold.
- `implement.py diff` marks sensitive files and lines that switch a check off.
- Its work comes back as a patch, compared through our own git. `apply` takes only the
  exact patch the gate passed on, and none that touches docs or the harness.
- The gate runs outside the sandbox (it needs PyPI and sockets), so Claude reads the diff
  before running it. Job files (answers, patches, refused calls) stay in
  `~/pv-agent/jobs/`.
- Google permits calling the unmodified `agy -p` from another tool (its FAQ, checked
  2026-12-21); never read or reuse its sign-in tokens.

## Questions to the owner

One message, all questions, ranked by importance, each with a proposed default the owner
can accept with "ok". Claims are labelled verified / inference / assumption / estimate.

## Review protocol

- Reviewers get only: the diff as a patch file, the slice spec and plan paths, `AGENTS.md` and rules
  (they read them), and the check command. Never the author's reasoning, chat history, real data or
  secrets. Reviewers are read-only (Read, Grep, Glob).
- Severity: **blocker** (wrong result, data loss, security or privacy hole),
  **important** (will cause bugs or breaks a project rule), **nit**.
- Fix blockers and important findings, then re-review. Stop when none remain, however
  many rounds that takes (owner, 2026-12-21). When the rounds stop converging, look for the common
  cause and redesign instead of patching; ask the owner when stuck. Nits are listed once and never
  looped on.
- **Rare cases** (owner, 2026-12-24): for each finding ask first how likely it is for one person with two machines. One that
  needs two unusual things at once is fixed when that costs few or a medium number of tokens; otherwise it is noted as a
  known limit and does not count as "left". Where such a case can stop the app, a plain "thử lại" is enough: the owner
  accepts trying again once or twice, for rare cases only. Trying again helps nobody who does not notice, so a rare case
  that loses data silently or shows NSFW is told to the owner before it is left. Applied the same way each time (owner, 2026-12-24):
  1. **Count the accidents.** Ordinary, so 0: Drive late or out of order, a machine off for weeks, both machines editing one record,
     restoring any listed backup (whatever the reason), a PIN that ends while a page is open. Rare starts at 2.
  2. **Silent loss or NSFW shown**: fixed at 0–1; at 2 or more fixed when small (about 20 lines, no new state) or by removing code,
     else told to the owner.
  3. **What the owner can see** (a message, wrong words): fixed at 0–1; at 2 or more its price includes the review round it causes,
     so it is usually noted.
  4. **Ask about the mechanism**: at a second rare finding on a part already patched, can its cause, or the part, go? A plan names the
     real situation each part is for.

## Phase review (owner decision, 2026-11-25)

Slice reviews see one change at a time; a phase review looks at the whole code as it
stands, to catch problems that sit between slices. It runs at the end of **Phase 2**
(privacy foundation) and then every three phases: after **Phase 5** (sync), **Phase 8**
(Reader and RAG) and **Phase 10**. Both reviewers (`code-reviewer`, `privacy-reviewer`)
get the whole backend, the specs and the check command; the same severity and review
rules apply. Findings are fixed before the next phase starts.

## Git

- Work on `main`. A branch only for risky changes (large migration, sync format).
- Conventional Commits 1.0 in English, small commits: `feat(vault): …`,
  `fix(users): …`, `docs: …`, `chore(harness): …`, `test(…)`, `refactor(…)`.
- Only Claude commits and pushes. Code is pushed after its review and a green gate, never
  before; docs-only changes need no gate. CI repeats the gate on GitHub Actions
  (`windows-latest`).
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
next step. The owner is asked only for decisions and things only they can do.
