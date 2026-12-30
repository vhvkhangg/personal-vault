# Progress

Single place for project state. Update at every step boundary; history lives in git,
decisions in the specs (`docs/modules/`) and plans (`docs/plans/`). Keep "Now" short: the
session-start hook prints it every time.

## Now
- **The owner's list of 2026-12-27** (`docs/plans/before-ui.md`): everything not tied to the UI, Phase 10's modules included, before
  Phase 9. Every question is answered. Step 1 (what goes from films and people) is done (2026-12-28).
  Step 2, stories and films (`docs/modules/work-parts.md`, approved 2026-12-28), in four plans: chapters and progress (done 2026-12-28),
  episodes, summaries and stages, summaries with an AI: all done 2026-12-28. Step 3, finance (`docs/modules/budgets-repeats-mail.md`, approved 2026-12-28): report periods, budgets, repeats and
  bank e-mails: all done 2026-12-29; "Xem thử" read the owner's newest mails right, nothing was saved. **Step 4, small gaps** (`docs/modules/small-gaps.md`: places, notes, collections, pictures, feeds, dates in the API): approved by the owner on 2026-12-29; small plans, one after the other. Before it, asked for by the owner on 2026-12-29, one after the other: "Ghé gần nhất" of a place (done 2026-12-29), reading runs gone (done 2026-12-29), height and weight gone (done 2026-12-29), the page "Thùng rác" (done 2026-12-29), pictures go to the trash first (done 2026-12-29), deleted in the trash = gone from Google Drive too (done 2026-12-29). Now the plans: dates in the API (done 2026-12-29), captions of pictures (done 2026-12-29), the price of a place (done 2026-12-30), what is near a place (done 2026-12-30), import of places (done 2026-12-30), highlights, tasks and footnotes in Markdown (done 2026-12-30), links between notes and their laid-out page (done 2026-12-30), pictures in the text of a note (done 2026-12-30), "Nằm trong bộ sưu tập" on every entry's page (done 2026-12-30), collections that fill themselves (done 2026-12-30), a mistyped number is refused, never lost (asked for by the owner, done 2026-12-30), read marks of articles (done 2026-12-30), pictures of articles (done 2026-12-30), a date is picked from a calendar and read day first (asked for by the owner, done 2026-12-30), names instead of ids on the admin's pages (done 2026-12-30), and last `docs/plans/gaps-13-picture-check.md` (planned; for Gemini: its week starts again on 2027-01-04 09:47; run it then with `/implement`, between two jobs). **Next: step 5, search** (`docs/plans/before-ui.md`), first its spec for the owner's approval.
- **Codex read the whole code** (sync, privacy, money, harness; 2026-12-27) before its account ended on 2026-12-29. Of its 26 findings outside the harness 17 held and are fixed
  (2026-12-28); the others are known limits in the specs or did not hold.
- **Backup, sync and restore** (S1–S10) and the ideas to have before real data are done (2026-12-26; specs in `docs/modules/`). Left: sample files (A9) just before real use.
- **No real use and no data before the whole project is done**, backend to frontend (owner, 2026-12-24; `PROJECT-BRIEF.md` §11). Rare bugs: `workflow.md` → Review protocol.
- **Phase 9 (UI) waits until the owner says so**; there is no hurry. Phase 5 slice 10 (real run) waits for the owner actions below.
- **Tokens, to check**: measure the implementer again with the reading rule of 2026-12-24 (22 jobs before it: 56% of its cost was reading new content).
- **Known limits left as they are** (owner): `sync.md` → An NSFW mark does not wait (2026-12-25); a lock pressed in another tab in the same moment as a new
  password or a second login can be undone, because Django keeps the session's data or key there (2026-12-24).
- The desktop is the main development machine (owner, 2026-12-21). `scripts\try.cmd` starts the real app on data of its own.
- Gate: 8–12 min on the desktop (6 cores, 2026-12-24). `--fast` leaves the canary scan out.
- The repo is public since 2026-12-21 (owner), so CI runs again. No real data, name or secret may ever reach a commit.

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
- [ ] Before entering real data (backups need it) and for slice 10: press "Bật đồng bộ"
      (admin → Đồng bộ → Máy này); the laptop alone is enough for backups, both machines
      for slice 10.
- [ ] After updating to slice 8.4 with real data: press "Cập nhật chỉ mục" once on the
      search page (owner guide → Tìm trong vault).
- [ ] At first real use: connect Gmail on "Thư ngân hàng" with the key file kept until then (Google gives it once), choose the day, "Bắt đầu đọc"
      (owner guide → Tự ghi từ thư MB và MoMo).
- [ ] Optional now: first real run (owner guide → 1): create the
      account, set the PIN, open admin with it.

## Resume
After a usage-limit reset, say "tiếp tục" in the same session. In a new session run
`/resume` in Claude Code: it reads this file, git state and the open implementer job, and
continues.
