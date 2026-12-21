---
name: privacy-audit
description: Audit a change for PUBLIC/PRIVATE leaks outside a slice review. Use when a diff touches selectors, API endpoints, search, dedup, dashboards, export, sync or RAG.
---

`/review` already dispatches the same reviewer; use this alone only for a change that has
no slice review.

1. Write the diff to a file and dispatch the `privacy-reviewer` agent with its path, the
   spec path and the check command. Its checklist is the audit
   (`.claude/agents/privacy-reviewer.md`, rules in `.claude/rules/privacy.md`).
2. Run the canary probes of the endpoints the diff touches (`-k`), or the whole canary
   when it changes shared visibility code.
3. Verify each finding, then report blocker / important / nit with `file:line`. Blockers
   and important findings are fixed before commit.
