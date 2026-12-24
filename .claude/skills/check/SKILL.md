---
name: check
description: Run the single quality gate (format, lint, types, import contracts, migrations, tests, coverage, dependency audit). Use before reporting any work as done and before every commit that touches more than docs.
---

Run:

```
uv run python scripts/check.py
```

The script prints only failures and ends with one summary line; exit code 0 means green.
Useful flags: `--fast` (skips the canary scan, coverage and pip-audit, for quick loops while coding — the
full run is still required before commit), `--only <step>` to rerun one step.

When a step fails:
- Read the failure, fix the cause (never silence a rule, add `# noqa`, `# type: ignore`
  or lower a coverage threshold without telling the owner why).
- Rerun the failed step with `--only`, then the full gate.
- A failing pip-audit for a dependency: report it with the advisory id and the fixed
  version; upgrading a dependency follows `/version-check`.

Never report code as done, commit or push it unless the full gate is green (docs-only
changes need no gate: `docs/workflow.md` → Git).
