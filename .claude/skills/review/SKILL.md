---
name: review
description: Review a slice's diff with independent reviewers, check each finding, and close the slice when none remain. Used by /implement, or alone on commits.
argument-hint: "[plan path or commit range, optional]"
---

Review **$ARGUMENTS** (default: the open job, `uv run python scripts/implement.py diff`).
Follow `docs/workflow.md` → Review protocol.

1. **Patch.** Reviewers can only read files, so give them a file: the job's `work.patch`,
   or `git diff <range> --output=<scratchpad>/review.patch` for commits. Read it yourself
   first: scope, dependencies, secrets or real data, weakened tests, files marked `LOOK`.
2. **Reviewers.** Dispatch `code-reviewer`; also `privacy-reviewer` when the diff changes
   anything that shows, counts, exports, caches, logs or grants access to owner data,
   frontend included. Give each only: the patch path, the folder it applies to
   (`~/pv-agent/repo` for a job), the spec and plan paths, and the check command. In a
   second or third round: also the findings file and the patch of the round before
   (`work-<n>.patch` beside `work.patch`), to judge the fixes first. Use a fresh reviewer; resume
   the old one only within 5 minutes, after that its whole context is paid for again. A round that
   changes only tests needs no reviewer, only your own read and the gate (owner, 2026-12-24).
   Run `/migration-review` yourself if migrations changed. Check the tests cover every
   rule the plan lists.
   Until 2026-12-29 also ask Codex, for every slice (owner, 2026-12-23; `xhigh` for sync, restore, privacy or money):
   `codex exec -s read-only -m gpt-6.3-astra -c model_reasoning_effort=high -o <file> -`
   in the folder, prompt on stdin; too slow while the rest waits: `-c service_tier=fast` (1.5x speed, uses
   more quota; owner, 2026-12-23). A used-up quota: `CLAUDE.md` → The loop.
3. **Verify** each finding against the code; drop what does not hold.
4. **Findings left** (blocker or important): for a job, `/implement` step 4. For commits,
   put them in the plan's `## Review`. Nits are listed once.
5. **None left and the gate is green**: close the slice. Update the spec (the owner's
   decisions and anything the build settled), the affected docs and diagrams, delete the
   plan (git keeps it), mark the slice done in `docs/PROGRESS.md`, commit and push.
   If the same mistake or owner correction has now come up twice, make it a lint
   rule or a test that says how to fix it; only when a check cannot see it, propose one short rule or
   skill change (owner approves; prefer replacing a rule to adding).
   Report in ≤ 10 lines (Vietnamese) with the next step.
