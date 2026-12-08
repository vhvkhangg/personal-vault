---
name: implement-plan
description: Implement a Personal Vault slice plan from docs/plans/ (tests first, the gate, commits). Use when the owner says "làm theo docs/plans/..." or asks to implement a plan.
---

The plan in `docs/plans/` and the spec sections it links are the whole task. Claude
Code wrote them; the owner approved the spec.

1. **Read** `docs/PROGRESS.md`, the plan, the spec sections it links, and the rules for
   the files you will touch (`AGENTS.md` → Where things are): always
   `.claude/rules/coding-principles.md` and `.claude/rules/privacy.md`, plus
   `backend.md` for `backend/**` and `testing.md` for tests. Read surrounding code only
   as far as the change needs.
2. **Tests first** (Superpowers test-driven-development) for every rule the plan lists:
   write them, run them, see each fail for the right reason. Synthetic data only;
   PRIVATE test records carry `CANARY-PRIVATE`.
3. **Implement** the simplest complete change (`AGENTS.md` → Simplest complete change),
   in the layers the rules require. Stop and ask the owner when:
   - the plan or spec leaves open something that changes behaviour (do not guess);
   - a step is on the ask-first list (`AGENTS.md` hard rule 6) and the plan does not
     say the owner approved it;
   - the guard hook refuses a command (it says why).
   Never edit the spec or rewrite the plan; report what is wrong instead.
4. **Gate**: `uv run python scripts/check.py --fast` while working, then the full
   `uv run python scripts/check.py` until green (`.claude/skills/check/SKILL.md`). For
   migrations follow `.claude/skills/migration-review/SKILL.md`; for a new dependency
   `.claude/skills/version-check/SKILL.md`.
5. **Commit** small Conventional Commits after each green step. **Never push**: Claude
   pushes after its review (owner rule; the guard hook refuses it). In the last commit
   set the slice step in `docs/PROGRESS.md` to "review (Claude)".
6. **Report** (read by the owner and pasted into Claude Code as is), in Vietnamese, at
   most 12 lines: commits (`git log --oneline`), gate result and time, tests added,
   anything done differently from the plan and why, open questions, known risks. No
   prompt for the next step: the owner pastes this report into Claude Code for review.
