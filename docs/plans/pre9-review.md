# Work list from the full review before Phase 9

GPT-6.3-Astra read the whole repo (commit `fee450b`, 4 passes, read-only, 2026-12-21) and
reported 48 findings: A product and architecture, B harness and docs, C privacy and sync,
D modules and tests. Claude checked the ones marked ✔ against the code (D1 and D5 also by
running them); the others are plausible and are checked when their slice is planned. The
severity here is Claude's: Astra rated several rare failure chains as blockers.
This is not a plan for the implementer: each group below becomes one or more slice plans.
Delete an item when it lands and the file when it is empty.

The owner approved it all on 2026-12-21, with the decisions in `PROJECT-BRIEF.md` §11.

## 1. New workflow (first; everything else is built with it)
- B8 — CI: billing (owner), then a timeout that fits the gate.

## 2. Everyday bugs and privacy gaps (small, before Phase 9)
Three jobs; the first two are done (2026-12-21), the last is `pre9-4-stale-hides.md`:
- A1 ✔ — saving an open form overwrites what sync or another tab changed meanwhile.
- A2 ✔ — an image made Riêng tư on one machine can stay visible here during a conflict.
- C5 ✔ — hide, then delete for good: the hide is lost while the other machine holds a
  conflict.

## 3. Sync and restore, before real data
Rare chains, but the loss is silent.
- C1 ✔ — a received delete takes an image added in the seconds between push and apply.
- C2 ✔ — a replacement machine can reuse a bundle number the other one already has.
- C3 ✔ — restore trusts timestamps as proof of ancestry.
- C4 ✔ — restore compares only this machine's own bundles, so a hide received from the
  other machine can be undone if its file is gone.
- C6 ✔ — hides in readable files after a gap wait (known limit, `sync.md` slice 8).
- C13 (2026-12-21) — a delete inside a received bundle that waits hides nothing here until the
  bundle applies; a hide in the same bundle does.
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
