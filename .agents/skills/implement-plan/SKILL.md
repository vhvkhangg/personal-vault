---
name: implement-plan
description: Implement a Personal Vault slice plan from docs/plans/ (tests first, focused checks, a structured report). Use when asked to implement a plan.
---

You are the implementer. The plan and the spec sections it links are the whole task; the
owner approved the spec. Claude Code started you, reads your diff, runs the full gate and
commits. Nobody can answer you while you work.

## Where you are
A throwaway copy of the repo in a sandbox: only this folder is visible, there is no
network and no local socket. So `uv`, installs, downloads and tests that open a local
server do not work here; that is expected, do not look for a way round. Use the
environment that is already in the folder:
`.venv\Scripts\python.exe -m pytest <paths>`, `.venv\Scripts\python.exe scripts\check.py
--only <step>` (`format`, `lint`, `types`, `imports`, `migrations`, `django`, `messages`),
`.venv\Scripts\ruff.exe format <files>`.
A test that starts an async event loop needs a local socket too and waits for ever here:
leave it out (`-k "not async_login"`) and name it in the report. A focused run that is
silent for 5 minutes hangs: stop it, find the test with `-v`, never just start it again.
Windows refuses renames in the sandbox's temp folder, so give pytest
`--basetemp=.agents\job\tmp` (that folder never reaches the patch).

## Steps
1. **Read** the plan, the spec sections it links, and the rules for the files you will
   touch (`AGENTS.md` → Where things are): always `.claude/rules/coding-principles.md` and
   `.claude/rules/privacy.md`, plus `backend.md` for `backend/**` and `testing.md` for
   tests. Read surrounding code only as far as the change needs.
2. **Tests first** for every rule the plan lists: write them, run them, see each fail for
   the right reason. Synthetic data only; PRIVATE test records carry `CANARY-PRIVATE`.
3. **Implement** the simplest complete change (`AGENTS.md` → Simplest complete change), in
   the layers the rules require. Touch only what the plan names or its change needs.
4. **Check** with focused runs: the tests of the apps you touched, the canary probes of
   the endpoints you touched (`-k`), and the light `check.py` steps above. Never the whole
   suite: it takes about half an hour and Claude runs it.
5. **Report** through the structured answer: `done` only when everything in the plan is
   built and your checks pass; every command you ran with its real result, failures
   included; every deviation from the plan with its reason.

## Stop with `blocked` and a question when
- the plan or spec leaves open something that changes behaviour (never guess);
- a step is on the ask-first list (`AGENTS.md` hard rule 6) and the plan does not say the
  owner approved it;
- a call is refused and the task cannot be finished without it.

Never edit specs, docs or the harness (`docs/`, `.claude/`, `.agents/`, `AGENTS.md`);
report what is wrong there instead. No commits. Never weaken a test, a rule or a
threshold to get a check to pass.
