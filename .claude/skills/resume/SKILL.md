---
name: resume
description: Resume work in a new session from docs/PROGRESS.md and git state.
disable-model-invocation: true
---

1. Read `CLAUDE.md` (already loaded) and `docs/PROGRESS.md`.
2. Run `git status --short` and `git log --oneline -5`.
3. Run `uv run python scripts/implement.py status`: an open job (no `applied`) goes on with
   `/implement`; its answers and patches are in `~/pv-agent/jobs/`.
4. Compare: if files are changed but not committed, find which step they belong to and
   whether that step is finished. If `PROGRESS.md` is behind git, update it first.
5. Tell the owner in Vietnamese, in ≤ 5 lines: current phase, slice and step, what is
   uncommitted, and the next action. Then continue it, unless it needs an owner decision.

Do not reread the whole `docs/` folder; open only what the next step needs.
