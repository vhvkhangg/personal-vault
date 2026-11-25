---
name: privacy-audit
description: Audit a change for PUBLIC/PRIVATE leaks. Use when a diff touches selectors, API endpoints, search, dedup, dashboards, export, sync or RAG.
---

Rules being checked: `.claude/rules/privacy.md` and `docs/privacy.md`.

1. List what the diff adds or changes that **returns data**: endpoints, selectors, search
   or autocomplete paths, dedup checks, counts and charts, exports, RAG retrieval and
   citations, links between entries, admin views, log lines, error messages.
2. For each, confirm:
   - it reads through a selector that takes the privacy mode explicitly;
   - unknown mode is treated as PUBLIC; unknown sensitivity as PRIVATE;
   - PUBLIC mode returns 404 (not 403) for PRIVATE detail;
   - counts and aggregates use the filtered queryset;
   - links to PRIVATE entries vanish entirely in PUBLIC mode;
   - dedup hits on PRIVATE entries return only the fixed "already exists in a private
     entry" message;
   - URLs carry UUIDs only; logs carry IDs only.
3. Confirm tests: the canary test covers every new endpoint (run it), and new visibility
   logic has a hypothesis property test.
4. Dispatch the `privacy-reviewer` agent with only the diff (`git diff`), the slice spec
   path and the check command.
5. Report findings as blocker / important / nit with file:line. Blockers and important
   findings must be fixed before commit.
