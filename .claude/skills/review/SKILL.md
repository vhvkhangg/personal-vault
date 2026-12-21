---
name: review
description: Review a slice that Codex implemented (also when the owner pastes a Codex report); write findings into the plan for Codex, or close the slice when none remain.
argument-hint: "[plan path, optional]"
---

Review the slice whose plan is **$ARGUMENTS** (default: the slice in progress in
`docs/PROGRESS.md`). Follow `docs/workflow.md` → Review protocol.

1. **State.** `git status --short` must be clean (Codex commits its work); otherwise
   tell the owner what is uncommitted and stop. Find the slice's commits since the plan
   commit (`git log --oneline <plan-commit>..HEAD`).
2. **Gate.** Run `uv run python scripts/check.py`. A red gate is a blocker finding; do
   not review further until it is green. Green: push (Codex never pushes; only Claude
   does, owner 2026-12-08).
3. **Reviewers.** Dispatch `code-reviewer`; also `privacy-reviewer` when the diff touches
   selectors, API, search, export, sync or RAG. Give each only: the diff range
   (`git diff <plan-commit>..HEAD`), the spec and plan paths, and the check command.
   Run `/migration-review` yourself if migrations changed. Check the tests cover every
   rule the plan lists.
4. **Verify** each finding against the code before passing it on; drop what does not
   hold.
5. **Findings left** (blocker or important): replace the plan's `## Review` section with
   them (severity, `file:line`, problem, failure scenario, smallest fix; nits listed once),
   commit and push, update `docs/PROGRESS.md`. End with the prompt for Codex in a code
   block: `sửa theo mục Review trong docs/plans/<plan>.md`. After round 3 with findings
   still open, ask the owner instead.
6. **None left**: close the slice. Update the spec (the owner's decisions and anything
   the build settled), the affected docs and diagrams, delete the plan (git keeps it),
   mark the slice done in `docs/PROGRESS.md`, commit and push.
   If the same mistake or owner correction has now come up twice, propose one short rule
   or skill change that prevents it (owner approves; prefer replacing a rule to adding).
   Report in ≤ 10 lines (Vietnamese) with the next step.
