# Progress

Single place for project state. Update at every step boundary; history lives in git,
decisions in the specs (`docs/modules/`) and plans (`docs/plans/`). Keep "Now" short: the
session-start hook prints it every time.

## Now
- **Before Phase 9**, in the owner's order (2026-12-21, `docs/plans/pre9-review.md`): the new workflow, 16 small fixes,
  performance, the hang alarm and the comparison with other projects (`docs/plans/ideas.md`) are done. **Now: backup, sync and
  restore** (`docs/plans/sync-safety.md`, S1–S11): S1–S10 done, and with them "only NSFW is hidden" (`docs/plans/nsfw-only.md`).
  Then the ideas to have before real data, the small ideas; S11 (sample files) just before real use.
  **Phase 9 (UI) waits until the owner says so**; there is no hurry.
- **Asked for before S9** (owner, 2026-12-24): done. Nothing taken over from icm-architect; token use measured, rules for models,
  sessions and reading less in `CLAUDE.md` and `.agents/`; Superpowers and Serena off; `scripts\try.cmd` starts the real app on
  data of its own (`AGENTS.md` hard rule 3).
- **S8 tried in a real browser with it** (2026-12-24): the start, the restore page, the way back, a second start, a restore from the
  app, one with the database gone, and a damaged database all lead where the spec says. The five
  small gaps it showed are closed and tried the same way (S8c, `sync.md` → Nothing left to guess).
- **Tokens, to check**: measure the implementer again after a few jobs with the reading rule of 2026-12-24 (22 jobs before it: 56% of
  its cost was reading new content, the context filled up 23 times).
- **S9a, looking into a backup, done** (2026-12-24, `sync.md` → Looking into a backup): "Xem bản cũ" on the sync page and "Bản cũ" on every
  entry's page. Tried in a real browser: every state, the search and paging, a damaged and a cleared backup, no PIN, a lock in another tab.
- **Nothing made with the PIN leaves after it ended, done** (2026-12-24, `privacy.md` → Mode of a request, "Asked again"): one check for every page, in the
  middleware. Known limit (owner, 2026-12-24: leave it): a lock pressed in another tab in the same moment as a new password or a second login can be undone
  (Django keeps the session's data or key there, so the late save opens the PIN again).
- **No real use and no data before the whole project is done**, backend to frontend (owner, 2026-12-24; `PROJECT-BRIEF.md` §11). Rare bugs: `workflow.md` → Review protocol.
- **Is backup and sync too much?** Audited; the owner took every default of `docs/plans/simplify.md` (2026-12-24). In this order, one at a time:
  1. an NSFW picture shows without the PIN while its story waits as a conflict: **done** (2026-12-25, `sync.md` → An NSFW mark does not wait; `vault.md` → Privacy);
  2. seal with a key pair instead of a passphrase: **done** (2026-12-25, `sync.md` → The key (S5a)); opening is instant, so the retries for a busy machine are gone (about 900 lines less);
  3. rehearse two machines with two data folders (A8 of S11): **done** (2026-12-25, `backend/apps/sync/tests/test_rehearsal.py`: eight ordinary days, no fault of the app found);
     Then **pictures sealed with the sync key itself**, the image key of each machine goes (owner, 2026-12-25): **done** (2026-12-25, `media.md` → Storage and encryption; about 1,700 lines less);
  4. the small S9b with the choice per field: **done** (2026-12-25, `sync.md` → Choosing per field, Taking an old version back). Tried in a real browser: the choices of both
     pages, a conflict hidden without the PIN; taking back with every row on "Bây giờ", from the trash, with a new NSFW mark, and with the PIN closed meanwhile;
  5. S10, one status line: **done** (2026-12-25, `sync.md` → One status line). Tried in a real browser: not turned on, no backup today, changes waiting, the folder gone and back with one press, a bundle that
     cannot be used, asked for and answered, conflicts without and with the PIN, a phone's width. The sample files (A9) wait until just before real use.
- **Unknown watch date, done** (2026-12-25, `film.md` → Unknown watch date), the first of the ideas to have before real data. Tried in a real browser through the API and on the film's admin page.
- **Reading and watching runs, done** (2026-12-25, `vault.md` → Reading and watching runs). Tried in a real browser: adding, fixing and deleting runs of a story and a film, dates known only to
  the year or month and wrong ones, export, import, an NSFW story without the PIN, a phone's width; a run and a follow decision changed after their delete page was made are not deleted.
- **Nothing newer is deleted for good, done** (2026-12-25, `vault.md` → A form opened before a change): ledger entries, categories, credits,
  relationships, tags and tag groups, and several at once. Tried in a real browser with ledger entries: one and two changed in another tab, going back, deleting.
- **Possible duplicate transactions, done** (2026-12-25, `finance.md` → Possible duplicates): the button "Có thể trùng (N)" on the ledger, "Xóa" and "Không trùng". Tried in a real browser: an entry
  typed twice, its twin deleted or changed in another tab, a daily coffee and a new one, a withdrawal entered in two ways, a monthly fee, taking the mark back, an empty ledger, a phone's width.
- **Comparing a wallet with its real balance, done** (2026-12-26, `finance.md` → Wallet checks), the last of the ideas to have before real data: "Đối chiếu" on every wallet. Tried in a real browser: every walk-through of the spec,
  one form saved twice, a check deleted while its form was open, a card typed without the minus, USD, a closed wallet, 206 entries, the export, a phone's width.
- **Links without tracking parts and corrected headlines, done** (2026-12-26, `feed.md` → Rules), the first two of the small ideas. Tried in a real browser with made-up feeds: one article from two
  sources, a link pasted with VnExpress's tail, a site that corrects a headline, a link and a date, a saved article, an emptied one, the export.
- **Limits of a question to the assistant, done** (2026-12-26, `assistant.md` → Limits of a question), the last two of the small ideas: "Chỉ canon", "Phải có từ", "Không được có từ", "Sửa câu hỏi này". Tried in a real
  browser with a made-up vault and the real Ollama: every walk-through of the spec, a typo with and without vectors, a page that is not canon, a story marked NSFW after the answer, a phone's width.
- **Now**: nothing is open. What is left before Phase 9 waits for the owner's word (`docs/plans/ideas.md`): the update check, then the full export and the image check (`simplify.md`, item 7).
- **Left as they are** (owner, 2026-12-25): the known limits in `sync.md` → An NSFW mark does not wait, one of which can show an entry for a while after a restore. The notice for a hidden conflict is now "Có xung đột cần PIN để xem."
- The desktop is the main development machine (owner, 2026-12-21). Phase 5 slice 10 (real run) waits for the owner actions below.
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
