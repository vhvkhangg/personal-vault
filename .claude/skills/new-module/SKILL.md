---
name: new-module
description: Add a new Django app (module) following the project recipe.
argument-hint: "[module name]"
disable-model-invocation: true
---

Add the module **$ARGUMENTS** by following `docs/adding-a-module.md` step by step.

Before creating anything, confirm with the owner (one batched message with defaults):
- the app label (it is permanent; renaming later needs the owner),
- the default sensitivity (PUBLIC or PRIVATE; unclear means PRIVATE),
- which slice of `docs/roadmap.md` it belongs to.

Then continue as a normal `/slice`: spec first, owner approval, plan, tests first.
Register the app's layers in the import-linter contracts in `pyproject.toml` in the same
change, so the layering rules apply from the first commit.
