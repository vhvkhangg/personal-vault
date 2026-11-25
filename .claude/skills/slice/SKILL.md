---
name: slice
description: Run one feature slice end to end (spec → approval → plan → tests → code → check → review → commit → docs).
argument-hint: "[module] [slice name]"
disable-model-invocation: true
---

Run the slice **$ARGUMENTS** following `docs/workflow.md`. Read only the docs you need:
`docs/PROGRESS.md`, the slice entry in `docs/roadmap.md`, `docs/modules/<module>.md`,
and the rules that load for the files you touch.

1. **Spec.** Create or update `docs/modules/<module>.md` (template in
   `docs/adding-a-module.md`). Batch every open question into one message, ranked, each
   with a default. Stop until the owner approves.
2. **Plan.** Write `docs/plans/<phase>-<slice>.md`, one page max: goal, files, tests,
   risks, what the owner can use at the end. Update `docs/PROGRESS.md`; commit docs.
3. **Tests first** for business and privacy rules (`testing.md`). Run them; they must
   fail for the right reason.
4. **Implement** the minimum complete change (`CLAUDE.md` ladder). Anything on the
   ask-first list stops here for the owner.
5. **`/check`** until green. Run `/migration-review` if migrations changed.
6. **Review.** Dispatch the `code-reviewer` agent; also `privacy-reviewer` when the diff
   touches selectors, API, search, export, sync or RAG. Give reviewers only: the diff
   (`git diff`), the spec path, and the check command. No reasoning, chat history,
   real data or secrets. Fix blocker/important findings and re-review; stop when none
   remain, max 3 rounds, then ask the owner. List nits once.
7. **Commit and push** (Conventional Commits), only with `/check` green.
8. **Docs.** Update affected docs and diagrams, mark the slice done in
   `docs/PROGRESS.md`, commit. Report to the owner in ≤ 10 lines (Vietnamese): what
   changed, test results, remaining risks, next step.
