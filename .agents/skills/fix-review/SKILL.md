---
name: fix-review
description: Fix the review findings Claude Code sends after reading your diff. Use when given review findings to fix.
---

Same place, limits and report as `implement-plan`.

1. For each finding, read the code at its `file:line` and the rules for that file.
2. For every **blocker** and **important** finding: first a test that fails because of the
   problem (when it is a behaviour), then the smallest fix. Nits only when trivial.
   If you disagree with a finding, do not fix it: say why in `deviations`, with the line
   and a scenario.
3. Look for the same mistake elsewhere in your own diff and fix it there too.
4. Focused checks again, then the report: in `summary`, one line per finding, `fixed` or
   `not fixed: <reason>`.
