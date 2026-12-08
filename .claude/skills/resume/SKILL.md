---
name: resume
description: Resume work in a new session from docs/PROGRESS.md and git state.
disable-model-invocation: true
---

1. Read `CLAUDE.md` (already loaded) and `docs/PROGRESS.md`.
2. Run `git status --short` and `git log --oneline -5`.
3. Compare: if files are changed but not committed, find which step they belong to and
   whether that step is finished. If `PROGRESS.md` is behind git (for example Codex
   committed a step without ticking it), update it first.
4. Tell the owner in Vietnamese, in ≤ 5 lines: current phase, slice and step, whose turn
   it is (owner, Claude or Codex), what is uncommitted, and the next action.
5. If the next step is Claude's (spec, plan, `/review`, closing docs), continue it unless
   it needs an owner decision. If it is Codex's, stop and give the exact words to type in
   Codex.

Do not reread the whole `docs/` folder; open only what the next step needs.
