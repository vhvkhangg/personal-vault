---
name: fix-review
description: Fix the review findings Claude Code wrote into a plan's "## Review" section. Use when the owner says "sửa theo mục Review trong docs/plans/..." or asks to fix review findings.
---

1. Read the plan's `## Review` section and, for each finding, the code at its
   `file:line` and the rules for that file (`AGENTS.md` → Where things are).
2. For every **blocker** and **important** finding: first a test that fails because of
   the problem (when it is a behaviour), then the smallest fix. Nits only when trivial.
   If you disagree with a finding, do not fix it: say why in the report, with the line
   and a scenario.
3. Gate: `uv run python scripts/check.py` green.
4. Commit (Conventional Commits, `fix(<app>): ...`); never push. In the plan, add
   `fixed in <short hash>` (or `not fixed: <reason>`) after each finding; do not delete
   findings, Claude Code does that when the review is clean.
5. Report like `implement-plan` step 6: commits, gate, what was fixed, what was not and
   why. No prompt for the next step: the owner pastes this report into Claude Code.
