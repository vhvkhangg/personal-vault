# Work list from the full review before Phase 9

GPT-6.3-Astra read the whole repo (commit `fee450b`, 4 passes, read-only, 2026-12-21) and
reported 48 findings: A product and architecture, B harness and docs, C privacy and sync,
D modules and tests. Claude checked the ones marked ✔ against the code (D1 and D5 also by
running them); the others are plausible and are checked when their slice is planned. The
severity here is Claude's: Astra rated several rare failure chains as blockers.
This is not a plan for the implementer: each group below becomes one or more slice plans.
Delete an item when it lands and the file when it is empty.

## 1. New workflow (first; everything else is built with it)
- B1, B7 — the implementer (Antigravity) works in its own git worktree with its sandbox
  on, no commit, no push. Its hooks fail open on a crash, so the guard adapter answers
  `deny` on any internal error, a preflight proves that the guard refuses, and Claude
  checks the real diff. A separate Windows account (Astra's proposal) only if the sandbox
  test shows the worktree is not enough.
- B2 ✔ — `/review` pushes before the reviewers run: review first, push last.
- B3 — one full gate per candidate, run by Claude after the diff review; the implementer
  runs focused tests; `--fast` becomes a really small selection.
- B4, D3 ✔, D7 — the canary builds the whole vault again for each of 950 tests: setup is
  about two thirds of the time in a 5-test profile. Build once per worker, roll back per
  test, keep every probe, state and assertion; compute the sampled ids once and include a
  real hidden Reader page id in every session state.
- B5 ✔ — `delete_private()` leaves the hidden platform, so the differential check cannot
  see a leak that depends on it.
- B6 — job contract between Claude and the implementer: base commit, plan, allowed paths,
  focused tests in; structured status, changed paths, tests, open questions out.
- B8 — CI: billing (owner), then a timeout that fits the gate.
- B9 ✔ — reviewers can only read files: give them the patch as a file; merge
  `/privacy-audit` into the `privacy-reviewer` agent.
- B11, B12 — rules that contradict approved code (internal scope, local-only records);
  architecture checks must follow `api/` packages; the stale 2-week comment in
  `pyproject.toml`.

## 2. Everyday bugs and privacy gaps (small, before Phase 9)
- D1 ✔ — importing the app's own `…-all.md` export as a note makes a PUBLIC note that
  holds every PRIVATE row.
- D2 ✔ — the create APIs of story, film, person and account cannot say "Riêng tư".
- D5 ✔ — `facebook.com/profile.php?id=1` and `?id=2` compare as the same account.
- D6 ✔ — no way to read back why an entry is PRIVATE (NSFW, override or default).
- D4 ✔ — articles cached from a feed's old address follow the feed's new visibility.
- D8 ✔ — import confirmation does not notice that a linked story or person changed.
- D9 ✔ — an ambiguous `[[link]]` is stated as the certain first appearance.
- A1 ✔ — saving an open form overwrites what sync or another tab changed meanwhile.
- A2 ✔ — an image made Riêng tư on one machine can stay visible here during a conflict.
- A3 ✔ — a wallet's currency can change while the other machine adds its first entry.
- A4 ✔ — trashing an old wallet changes the balance of the wallets it paid into.
- A6 ✔ — a wrong passphrase on the second machine is noticed only after it has claimed
  its name with it.
- C5 ✔ — hide, then delete for good: the hide is lost while the other machine holds a
  conflict.
- C7 ✔ — names and tags are read after the visibility check, not with it (tiny window).
- C8 ✔ — backup cleanup deletes any old `pv-*` folder in the data dir; if the owner sets
  the data dir and the Drive dir to the same folder, that can match `PV-Backup`.
- C12 ✔ — PRIVATE can survive a restart if the clock moved back.

## 3. Sync and restore, before real data
Rare chains, but the loss is silent.
- C1 ✔ — a received delete takes an image added in the seconds between push and apply.
- C2 ✔ — a replacement machine can reuse a bundle number the other one already has.
- C3 ✔ — restore trusts timestamps as proof of ancestry.
- C4 ✔ — restore compares only this machine's own bundles, so a hide received from the
  other machine can be undone if its file is gone.
- C6 ✔ — hides in readable files after a gap wait (known limit, `sync.md` slice 8).
- C9 ✔ — the restore command needs a readable local database.
- A5 ✔ — restore replays later edits, so it cannot undo a mistake: add a read-only look
  into an old backup.
- A7 ✔ — image keys exist only on Drive: put them in the daily backup; a second copy of
  the images on another disk.
- A8 — the two-machine rehearsal (Phase 5 slice 10) with made-up data.
- A9 — keep sample version-2 bundles as a compatibility test.

## 4. Inside Phase 9
- A10 — scope of React. A11 — lock, late responses, polling and closing as acceptance
  rules of the first window slice. A12 — exact results first, the written answer second.
- D10, D11 ✔, D12 ✔ — exact titles in search, lighter vector search, note lists without bodies.
- C11 ✔ — sync decrypts while holding the write lock. B10 — shorten a spec when it is touched,
  `sync.md` and `assistant.md` first.

## Not now
- C10 — simplify lost-bundle recovery: it works and is tested; revisit after the rehearsal.
