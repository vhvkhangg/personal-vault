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
   `docs/adding-a-module.md`, with "How the owner uses it": everyday walk-throughs with
   example values). While drafting, mark every point you cannot settle inline as
   `[NEEDS CLARIFICATION: …]` instead of guessing. Settle technical points yourself and
   say why (`AGENTS.md` → Talking to the owner). For a feature that is unfamiliar or
   complex (owner, 2026-12-21), first look at how 2–3 maintained open-source projects do
   it: search with generic technical terms only, and note in the spec, in a few lines,
   the approach chosen, why, and what was rejected. No copied code without a compatible
   license and a credit; a new dependency is still ask-first. Turn the rest into questions for the
   owner: one message, ranked, at most ~5, each in plain words with an everyday example
   and a default. Stop until the owner approves. Record the decisions in the spec; no
   marker may remain.
2. **Spec check** (adapted from Spec-Kit's checklist, MIT). Before the plan, check the
   spec and fix what fails:
   - every rule can be tested, with a concrete pass and fail;
   - PUBLIC mode is stated for every read, write, search, export and count;
   - every text the owner reads (labels, help texts, messages) is written out, in
     Vietnamese, with an example where the owner types a value;
   - defaults, order and empty states are stated; no dead end (a refusal says what to
     do instead);
   - nothing from another slice or "for later" crept in.
3. **Plan.** Write `docs/plans/<phase>-<slice>.md` for Codex (`CLAUDE.md` → Plans for
   Codex): goal, files and functions, tests to write first, approved ask-first items,
   risks, what the owner can use at the end, done when. No behaviour left open.
4. **Cross-check** (adapted from Spec-Kit's analyze): every rule and walk-through in the
   spec has a test line in the plan, every test line traces back to the spec, and names
   (functions, fields, messages) match between the two. Fix the plan or the spec.
5. **Hand over.** Update `docs/PROGRESS.md` (step: implementing, Codex), commit the docs
   and push. End with the prompt for Codex in a code block:
   `làm theo docs/plans/<phase>-<slice>.md`.
