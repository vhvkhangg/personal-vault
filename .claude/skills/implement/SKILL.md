---
name: implement
description: Have a separate implementer (headless Claude Code or Antigravity) write the code of a committed plan, review its diff, loop on findings, run the gate and commit. Use after a plan in docs/plans/ is committed, or to continue such a job.
argument-hint: "[plan path]"
---

Run the plan **$ARGUMENTS** (default: the one in `docs/PROGRESS.md`) to the end. The owner
allowed this loop without asking in between (2026-12-21); it stops only where step 6 says.
Run the long commands in the background and wait for them.

1. **Start.** Commit the spec and plan (local commit), then
   `uv run python scripts/implement.py start <plan> --engine claude|antigravity` (which one:
   `CLAUDE.md` → The loop). `implement.py status` shows a job
   that is already open: go on with it instead of starting over.
   Model: the default for real work; for small mechanical plans `--model sonnet:high` with
   Claude, `gemini-4-neon-high` or `-medium` with Antigravity.
2. **Read its answer.** It is a claim, not proof. `blocked`: answer from the spec with
   `continue`, or ask the owner if it is theirs to decide. Refused calls: see whether the
   task needed them or the agent strayed. `went silent`: the script stopped it after 15
   minutes without a call and names the last one; its work is kept. Find the cause first.
3. **Review the diff** (the printed `work.patch`) with `/review`. Look at every file marked
   `LOOK` and every line marked `CHECK SILENCED?`; a file marked `REFUSED` must be undone by
   the agent. Once you have read the whole diff yourself, start
   `uv run python scripts/implement.py check` (the full gate on the copy) in the background
   beside the reviewers; never `continue` while it runs.
4. **Findings left**: write them to a file in the scratchpad (severity, `file:line`,
   problem, failure scenario, smallest fix) and
   `uv run python scripts/implement.py continue <file>`; then step 3 on what changed. It
   keeps the same conversation, which knows the code. Go on until no
   blocker or important finding is left (owner, 2026-12-21).
5. **None left**: the gate must be green on this exact patch, so run `check` again if a fix
   came after it. Red: send the failure back with `continue`. Green: `apply`, then try
   what changed in the running app (`scripts\try.cmd`, made-up data) as the owner would and say what you saw; commit
   (Conventional Commits, small and by topic), push, see that CI is green, and close the slice (`/review` step 5).
6. **Stop and tell the owner** when: an ask-first item is not approved, a behaviour is
   open, the same failure comes back unchanged, rounds stop
   converging (each fix opens new cases: look for the common cause and propose a redesign), the barriers do not
   hold, or every weekly quota is used up
   (`agy usage`; the order: `CLAUDE.md` → The loop). A used-up 5-hour quota: another
   implementer can only take over with a new `start`, so in the middle of a job wait for the
   reset, then go on with `continue`.
