# Progress

Single place for project state. Update at every step boundary; history lives in git,
decisions in the specs (`docs/modules/`) and plans (`docs/plans/`). Keep "Now" short: the
session-start hook prints it every time.

## Now
- **Before Phase 9** (owner approved the list and its order, 2026-12-21;
  `docs/plans/pre9-review.md`): group 1 (new workflow: `/implement`, Antigravity in a
  sandboxed copy, review before push) and group 2 (16 small fixes) are done (2026-12-21).
  Order now (owner, 2026-12-21): **1. performance** (done 2026-12-21:
  pages and API under 0.11 s with 1 200 records of each kind, ~100 MB of memory; the AI model
  now fits the graphics card, `docs/modules/assistant.md` → Results) →
  2. a hang alarm inside `scripts/implement.py` (done 2026-12-21) → 3. compare each
  module with well-known open-source projects (done 2026-12-21: `docs/plans/ideas.md`) →
  4. group 3 (backup, sync, restore; design approved 2026-12-21: `docs/plans/sync-safety.md`,
  slices S1–S11, S1–S6 done 2026-12-22;
  **now first: only NSFW is hidden** (owner, 2026-12-22), design `docs/plans/nsfw-only.md` approved;
  N1, N2, N3 (one rule, the admin without the PIN, separate collections, the NSFW section in the API) and N4 (restore without the old
  database, picture keys and rare cases) done 2026-12-23; S8 (one app at a time, a restore cut off, restore from the app) done 2026-12-24; **now: "Before S9" below**, then S9 (draft: `s9-old-version.md`, whose way of writing back Codex refuted: redesign it, S9a look and compare, S9b take back) to S11 of `sync-safety.md` and the choice per field in a conflict) → 5. the
  ideas to have before real data, then the small ones (owner, 2026-12-21).
  **Phase 9 (UI) waits until the owner says so**; there is no hurry.
- **Before S9** (what the owner said on 2026-12-24), in this order:
  1. Look at https://github.com/RinDig/icm-architect: what it is, and what is worth taking over here. Propose; the owner decides.
  2. Tokens: the owner feels that Claude's quota went faster on 2026-12-23 and 24 and does not know whether that was useful work or a
     fault. Find out where they went. Then audit the instructions (`CLAUDE.md`, `AGENTS.md`, rules, skills, hooks) for what
     contradicts, is outdated or repeated; the owner read of `/doctor prompt-audit` for this (not checked: whether it exists).
  3. Test runs of the app: allowed by the owner until the backend and the UI are both finished, since there is no real data before that.
     Hard rule 3 in `AGENTS.md`, `.claude/rules/privacy.md` and the guard hook still forbid it: settle that change with the owner
     first, then try S8 (the start, the restore page, the way back).
  4. For `CLAUDE.md` → The loop, not written there yet: the implementer runs on Sonnet 5.6 or Opus 5.6, whichever fits the task, effort and
     ultracode free to choose; Codex always on GPT-6.3-Astra, effort free to choose; offer the owner a new session when one gets long.
- Code is written by a separate headless Claude Code until 2027-01-03 (owner, 2026-12-22;
  `CLAUDE.md` → The loop).
- The desktop is the main development machine (owner, 2026-12-21); its tools, dev data
  and models are set up. Phase 5 slice 10 (real run) waits for the owner actions below.
- Gate: 8–9 min on the desktop (6 cores, 2026-12-23). `--fast` leaves the canary scan out.
- The repo is public since 2026-12-21 (owner), so CI runs again. No real data, name or
  secret may ever reach a commit.

## Done
| Phase | Slices (specs; old plans in git history) | Finished |
|:-|:-|:-|
| 0 Analysis and decisions | — | 2026-11-24 |
| 1 Repo, harness, docs, skeleton | — | 2026-11-25 |
| 2 Privacy foundation | login, privacy mode, entry core + canary, names + dedup, tags, trash, search, reference data (`users.md`, `vault.md`); phase review 3 rounds | 2026-11-26 |
| 3 Fiction and film | Work + fiction, film, portability export (`fiction.md`, `film.md`, `portability.md`); phase review 2 rounds | 2026-11-26 |
| 4 People and accounts | person + relationship, accounts + platforms, follow log, quick check, credits (`people.md`) | 2026-11-30 |
| 5 Sync (in progress) | outbox, bundle format + keys, push + pull, apply + conflict queue, resolve conflicts, backups + restore, slice 6 review items, a lost bundle of the other machine, restoring past an own lost bundle (`sync.md`); phase review 2 rounds; slice 10 (real run) left | slices 1–5 by 2026-12-02; slices 6–9 and review 2026-12-09 |
| 6 Finance | wallets and categories (`finance.md`); review 3 rounds; Vietnamese for the older modules (`finance.md` → Slice 1b); review 2 rounds; ledger entries and balances (Slice 2); review 2 rounds; monthly report (Slice 3); review 1 round | 2026-12-13 |
| 7 Remaining modules | notes (`knowledge.md`; title, tags and Yêu thích in admin through the shared kit, `vault.md` → Phase 7); review 2 rounds; collections (`collection.md`; ordered items with notes, edited in one admin table); review 2 rounds; media (`media.md`; encrypted images in `PV-Media`, main image, per-image Riêng tư); review 2 rounds; places (`location.md`; address picked from the official ward and province list, coordinates and map link, photos); review 2 rounds; feed (`feed.md`; RSS sources, new articles local to each machine, saved articles as entries); review 2 rounds; import 1 (`portability.md` → Import; Truyện and Phim from CSV/JSON in admin, preview then write); review 2 rounds; import 2 (`portability.md` → Import from markdown files; `.md` files and Ghi chú); review 2 rounds | slice 1 2026-12-13; slices 2–3 2026-12-14; slices 4–7 2026-12-15 |
| 8 Reader and RAG | shared markdown parser and vault index (`reader.md`; Vault Obsidian in admin, broken links); review 2 rounds; Reader pages (`reader.md` → Slice 2; tree, rendered pages, Mục lục, backlinks, hover preview in admin, read API); review 2 rounds; chunk index and Reader search (`assistant.md`; Tìm trong vault by words and meaning through local Ollama, Tính vector); review 2 rounds; stories, films and places in the chunk index (`assistant.md` → Slice 4; Tìm trong, Cập nhật chỉ mục, re-flag on every write and sync); review 1 round; deterministic lookups (`assistant.md` → Slice 5; Tra cứu trang này: first appearance in Cốt Truyện, chapters, pages one link away); review 2 rounds; answers with progress and citations (`assistant.md` → Slice 6; Hỏi trợ lý and Hỏi về trang này through local Ollama, citations to the heading, Dừng, tag filter); review 2 rounds; evaluation set and model choice (`assistant.md` → Slice 7; `assistant_eval`, `bge-m3` and `qwen3.5:4b` measured on the laptop); review 2 rounds; evaluation fixes (Slice 7b; default `qwen3.5:4b`, page name in the prompt, leaked reasoning removed); review 1 round; phase review 3 rounds (one create path for named entries, the shared entry admin, a readable conflict page, Ollama busy vs off, links to Hỏi trợ lý and the index) | slices 1–5 2026-12-16; slice 6 2026-12-17; slices 7–7b 2026-12-18; phase review 2026-12-20 |

Known limits: a credit or a collection item with a trashed end keeps its old position
number when others move (order only, `people` slice 5, `collection` slice 2).
Kept from the Phase 8 review (nits): Dừng while a question is still searching lets
its embed call run on (up to 120 s); a feed's 20 s timeout is per read, not per
fetch; answer probes in the canary scan use the canary question only.

## Next
- Phase 9 (`docs/roadmap.md`), when the owner says so: design directions first, then slice by slice; Phase 5 slice 10 (real run) when
  sync is turned on on both machines. After slice 10, revisit the kept limit on hides in
  files skipped after a gap (sync.md slice 8 → Known limit).

## Owner actions
- [ ] Desktop: create `.env` with `PV_ANSWER_MODEL=qwen3.5:9b` (owner guide → Hỏi trợ lý).
- [ ] Before entering real data (backups need it) and for slice 10: press "Bật đồng bộ"
      (admin → Đồng bộ → Máy này); the laptop alone is enough for backups, both machines
      for slice 10.
- [ ] After updating to slice 8.4 with real data: press "Cập nhật chỉ mục" once on the
      search page (owner guide → Tìm trong vault).
- [ ] Optional now: first real run (owner guide → 1): create the
      account, set the PIN, open admin with it.

## Resume
After a usage-limit reset, say "tiếp tục" in the same session. In a new session run
`/resume` in Claude Code: it reads this file, git state and the open implementer job, and
continues.
