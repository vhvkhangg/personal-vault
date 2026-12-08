---
name: slice
description: Prepare one feature slice for Codex (spec → owner approval → plan). Codex implements; /review follows.
argument-hint: "[module] [slice name]"
disable-model-invocation: true
---

Prepare the slice **$ARGUMENTS** following `docs/workflow.md`. Read only the docs you
need: `docs/PROGRESS.md`, the slice entry in `docs/roadmap.md`, `docs/modules/<module>.md`,
and the code the slice will touch (enough to name files and functions in the plan).

1. **Spec.** Create or update `docs/modules/<module>.md` (template in
   `docs/adding-a-module.md`). Batch every open question into one message, ranked, each
   with a default. Stop until the owner approves. Record the owner's decisions in the
   spec.
2. **Plan.** Write `docs/plans/<phase>-<slice>.md` for Codex (`CLAUDE.md` → Plans for
   Codex): goal, files and functions, tests to write first, approved ask-first items,
   risks, what the owner can use at the end, done when. No behaviour left open.
3. **Hand over.** Update `docs/PROGRESS.md` (step: implementing, Codex), commit the docs
   and push. Tell the owner the next step: open Codex and type
   "làm theo `docs/plans/<phase>-<slice>.md`".
