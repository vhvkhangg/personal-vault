# Progress

Single place for project state. Update at every step boundary; history lives in git.

## Now
- Phase 0 (analysis and decisions): **done** on 2026-11-24.
- Phase 1 (repo, harness, docs, skeleton): **done** on 2026-11-25. `/check` green
  locally and CI green on `windows-latest` (commit `197da32`). Three review rounds; the
  owner approved the 10 privacy-design additions now in `docs/privacy.md`.
- Phase 2, slice 1 **Login**: **done** on 2026-11-25 (single account, 5 failures →
  15-minute lock, login API). Code + privacy review: 2 rounds, no blocker or important
  left. Spec `docs/modules/users.md`, plan `docs/plans/2-1-login.md`.
- Phase 2, slice 2 **Privacy mode**: **done** on 2026-11-25 (6-digit PIN, PRIVATE mode
  with 10-minute idle lock, admin only in PRIVATE, Khóa button, `reset_pin`). Code review
  1 round + privacy review 3 rounds; no blocker or important left. Spec
  `docs/modules/users.md`, plan `docs/plans/2-2-privacy-mode.md`.
- Phase 2, slice 3 **Entry core and canary harness**: **done** on 2026-11-25 (Entry
  fields, kinds registry, one visibility filter, read-only entries API, canary scan over
  every endpoint). Code + privacy review: 3 rounds each; round-3 findings (registry
  allow-list of safe conditions, no schema-hidden API routes) fixed without a 4th round.
  Spec `docs/modules/vault.md`, plan `docs/plans/2-3-entry-core.md`.
- Phase 2, slice 4 **Names and dedup**: **done** on 2026-11-25 (entry names, one primary,
  normalisation, exact + similar dedup with FTS5, PUBLIC-mode private flags, canary over
  dedup). Code + privacy review: 3 rounds each; round 3 clean. Spec
  `docs/modules/vault.md`, plan `docs/plans/2-4-names-dedup.md`.
- Phase 2, slice 5 **Tags**: **done** on 2026-11-25 (tag groups, word-capital tag
  names, fixed-id seed, single-choice groups, AND filter, PUBLIC mode hides private-only
  tags and empty groups, tag management PRIVATE-only). Code + privacy review: 3 rounds
  each; round 3 clean. Spec `docs/modules/vault.md`, plan `docs/plans/2-5-tags.md`.
- Phase 2, slice 6 **Trash**: **done** on 2026-11-25 (`deleted_at`; `visible` = live,
  `in_trash` = same rule; trash, restore, purge, empty; dedup checks the trash; trash
  API; canary write probes that roll back and flag any change to PRIVATE rows). Code +
  privacy review: 2 rounds each; round 2 clean. Spec `docs/modules/vault.md`, plan
  `docs/plans/2-6-trash.md`.
- Phase 2, slice 7 **Search**: **done** on 2026-11-25 (global search grouped by module,
  50 in all; module search 100, paged; one FTS5 document per entry kept in step by
  `save_with_stamp`; search sources registry; `vault.internal` behind an import-linter
  allow-list). Code + privacy review: 3 rounds each; round 3 clean. Spec
  `docs/modules/vault.md`, plan `docs/plans/2-7-search.md`.
- Phase 2, slice 8 **Reference data**: **done** on 2026-11-26 (249 countries, 183
  languages, 155 currencies; currencies and minor units from the official ISO 4217 list,
  names and symbols from CLDR via a one-off Babel 2.18.0 run; fixed ids, file only
  grows; insert-only load; read-only API; admin renames shown in both modes). Code +
  privacy review: 2 rounds each; round 2 clean. Spec `docs/modules/vault.md`, plan
  `docs/plans/2-8-reference-data.md`.
- **Phase 2 done** on 2026-11-26. Whole-code review (code + privacy), 3 rounds each; no
  blocker, no PUBLIC-mode leak found. Fixed: selectors/services split into packages;
  Phase 3 entry points (`services.create_entry`, `selectors.entry_rows`,
  `search_sources.register` allowed, one error mapping); name index rowid map
  (migration 0012, owner approved); tags in Vietnamese order; canary blind spots
  (text forms, ids in bodies, generic row watch) and speed (`/check` about 8.5 → 3 min);
  architecture guards (no reaching into another app's package, mode decided only in
  `users`); `fast-uri` 3.1.9 in the Archify lockfile; Phase 5 sync plan for records that
  are not entries. Round-3 code finding (a submodule imported by name) fixed and tested
  without a 4th round.
- Phase 3, slice 1 **Work + fiction**: **done** on 2026-11-26 (`vault.Work` and the shared
  work rules; `fiction` with API, admin, search; vault write endpoints for names, tags,
  rating, favourite, sensitivity; PUBLIC mode never creates, keeps or pins a PRIVATE or
  PUBLIC-pinned record, and may only hide). Code + privacy review: 3 rounds each; the
  round-3 finding (a PUBLIC pin riding along with NSFW) fixed and tested without a 4th
  round. Spec `docs/modules/vault.md` → Phase 3, `docs/modules/fiction.md`; plan
  `docs/plans/3-1-work-fiction.md`.
- Phase 3, slice 2 **film**: **done** on 2026-11-26 (films and series on `Work` with a
  style, cast and an episode list with watched marks; counts computed from the list;
  API `/api/film` and `/api/episodes`; admin with per-season summary and module status
  labels, for fiction too). Code + privacy review: 2 rounds each; round 2 clean. Spec
  `docs/modules/film.md`, plan `docs/plans/3-2-film.md`.
- Phase 3, slice 3 **portability export**: **done** on 2026-11-26 (one markdown table per
  module, PUBLIC only by default, `include_private` only in PRIVATE mode with a "Riêng
  tư" column and the `-all` file; exporters registry; admin home box). Code + privacy
  review: 1 round each, no blocker or important; nits fixed. Spec
  `docs/modules/portability.md`, plan `docs/plans/3-3-export.md`.
- **Phase 3 done** on 2026-11-26. Phase review (owner asked, outside the schedule): code
  + privacy, 2 rounds each, no PUBLIC-mode leak. Fixed: modules may not reuse a shared
  Work or Entry field; one ordered Work field list and `work_data()`; author and cast
  inputs out of autofill; a full test of PUBLIC-mode sensitivity changes; private
  exports only from requests started in the app; canary probes no tag-link ids (gate
  about 4 minutes; watch it as modules grow).
- Phase 4, slice 1 **Person and Relationship**: **done** on 2026-11-27 (`people` app;
  roles with defaults by role, "Chính tôi" never PUBLIC through a vault pin rule;
  gender, birthday, height, weight; relationships between any two people with "Còn
  liên lạc", shown only when both are, a new rev but no new date on link writes; purge
  of a PUBLIC person removes its links, owner approved; shared admin kit; export;
  canary probes target their own records). Code + privacy review: 2 rounds each, no
  blocker or important left. Spec `docs/modules/people.md`, plan
  `docs/plans/4-1-people.md`.
- Phase 4, slice 2 **Accounts and platforms**: **done** on 2026-11-29 (accounts with
  platform, handle, id, link, names and a person shown only when visible; Công khai by
  default, Cá nhân through the sensitivity; one account per (platform, id), a clash with a
  hidden one says only the fixed text; 12 seeded platforms; owner-added ones shown in
  PUBLIC mode only when a PUBLIC account uses them; changing an account's person needs
  PRIVATE mode, owner approved; export). Code + privacy review: 2 rounds each; round 1
  blocker fixed, round 2 clean. Spec `docs/modules/people.md` → Slice 2, plan
  `docs/plans/4-2-accounts.md`.
- Phase 4, slice 3 **Follow decision log**: **done** on 2026-11-29 (a history of follow
  decisions per account with date, reason and place seen; the newest is current, shown,
  filterable and exported; an account saved with its first decision in one step; admin
  history and new-decision fields, a decision page). Code + privacy review: 2 rounds
  each, no blocker; round 2 clean. Spec `docs/modules/people.md` → Slice 3, plan
  `docs/plans/4-3-follow-log.md`.
- Phase 4, slice 4 **Quick check**: **done** on 2026-11-30 (paste a link, handle, id or
  name and see the matching accounts, live or in the trash, with how each matched; the
  fixed private text only when the exact matches are hidden ones alone; a prefilled
  "Thêm" form when nothing exact exists; API `POST /api/accounts/check`, admin page).
  Code + privacy review: 2 rounds each; round-1 blockers (an unreadable link crashed the
  check; a hidden flag beside a visible match) fixed; round 2 privacy clean; the last
  code finding (more share-link path words) fixed without a 3rd round. Spec
  `docs/modules/people.md` → Slice 4, plan `docs/plans/4-4-quick-check.md`.
- Phase 4, slice 5 **Credits and "Chuyển thể từ"**: **done** on 2026-11-30 (a story's
  authors and artists, a film's directors, screenwriters and cast as credits to people,
  with characters and the owner's order; a film's source story, the "chuyển thể từ
  truyện" filter and a story's films; both shown only when both ends are; positions are
  ranks among visible credits and a move needs PRIVATE mode; the typed names converted
  by a reversible data migration and the text columns dropped, owner approved; export
  columns; admin credit page and filters; people selectors and admin split into
  packages). Code + privacy review: 3 rounds each; round-1 blocker (a position gap
  showing a hidden credit) fixed; round 3 clean. Spec `docs/modules/people.md` → Slice 5,
  plan `docs/plans/4-5-credits.md`. Known: a credit with a trashed end keeps its old
  number when others move (order only).
- **Phase 4 done** on 2026-11-30 (people, accounts and platforms, follow log, quick
  check, credits).
- Phase 5, slice 1 **The outbox**: **done** on 2026-11-30 (`vault.SyncChange`: one change
  per write, ids and revs only, in the writer's transaction; entries record through
  `create_entry` / `save_with_stamp`, other records through `insert_record` /
  `save_record` / `delete_record`; `rev` on tag groups, tags, reference rows, platforms,
  relationships and credits; links no longer move their ends' revs and `bump_rev` is
  gone; a save that changes nothing records nothing; seeded rows share `SEED_REV`; data
  migrations record every existing record, owner approved; the outbox completeness test
  with chain checks and a record table; admin list read-only). Code + privacy review: 2
  rounds each; round-1 code findings (no-op saves, a broken chain, migration order,
  scan and table guards) fixed; round 2 clean. Spec `docs/modules/sync.md` → Slice 1,
  plan `docs/plans/5-1-outbox.md`.
- Phase 5, slice 2 **The bundle format and the keys**: **done** on 2026-12-01 (`pyrage`
  1.4.0 and `keyring` 25.7.0, owner approved; the `sync` app: this machine's name,
  `manage.py sync_setup`, the passphrase (12+ characters, NFC) only in Windows Credential
  Manager under a per-environment entry, admin status; `vault.internal` reads every
  column of every synced model by the record table's rules; `sync.records` collapses
  unsent changes per record in one transaction; `sync.bundle` format v1 = age(gzip(JSON))
  with fixed errors, shape and applied-schema checks; import-linter lets only the
  push/pull use records and bundles). Code + privacy review: 3 rounds each; round-1
  importants (shared dev/prod key entry, an unguarded read scope, NFC, shapes, schema
  source, consistent reads) and round-2 importants (an evaluated change list, an
  unguarded opened bundle) fixed; round 3 clean. Spec `docs/modules/sync.md` → Slice 2,
  plan `docs/plans/5-2-bundle.md`.
- Phase 5, slice 3 **Push and pull**: **done** on 2026-12-01 (`PV_SYNC_DIR` →
  `PV-Sync`; push seals the waiting changes into the next numbered bundle, temp file then
  rename, never replacing a file, marks exactly those changes sent; pull receives the
  other machine's bundles in order, waits at a gap, keeps no content; a sealed machine
  file checks the passphrase and the name; "Đồng bộ ngay" in admin and `sync_now`; the
  guard hook protects the real sync folder and the real passphrase). Code + privacy
  review: 2 rounds each, round 2 clean. Spec `docs/modules/sync.md`, plan
  `docs/plans/5-3-push-pull.md`.
- Phase 5, slice 4 **Apply and conflict queue**: **done** on 2026-12-01 (received
  bundles apply in order, one per transaction, by the rule table; records checked
  against the models and written as stored by `vault.replica`; clashes and missing
  links wait as conflicts; admin shows the queue with both versions, PRIVATE only;
  automatic sync at start and every 15 minutes in the real app). Code + privacy review:
  2 rounds each, round 2 clean. Spec `docs/modules/sync.md`, plan
  `docs/plans/5-4-apply.md`. The Windows desktop app is decided for Phase 9 (brief §9).
  Owner decision (2026-12-01): a hide made on the other machine applies at once even
  while its record waits in a conflict (judged on the other machine's own rows); review
  round 3 found and fixed the person-role case.
- Gate speed (measured 2026-12-01, gate ~27 min): the canary scan is ~10.5 min in three
  tests (414 s, 111 s, 104 s); each sync test 10–16 s (real age/scrypt); tests run on one
  core of 16. Approved by the owner (2026-12-01): add `pytest-xdist` (3.8.0 on PyPI,
  2025-07-01; check it on Python 3.14 and with pytest-cov, record it in
  `docs/tech-stack.md`), split the canary scan per probe so it runs in parallel (same
  checks), and a fast fake cipher in most sync tests (a few keep the real one). Target:
  gate ~6–8 min (estimate). **Done** on 2026-12-01: `pytest-xdist` 3.8.0 with `-n auto`
  in the gate; the `Cipher` adapter and a fast fake (four sync tests keep the app's age
  cipher); the canary as one test per probe (466 tests, each on fresh fixtures, same
  checks). Gate ~27 min → 5.5 min (verified, desktop, 16 cores). Code + privacy review.
- Working rule (owner, 2026-12-01): each slice starts in a fresh session with `/resume`.
- Phase 5, slice 5 **Resolve conflicts**: built 2026-12-02 ("Giữ bản máy này" / "Lấy bản
  máy kia" in admin, for the whole record; the result travels based on the other
  machine's rev; never un-hides, a version deleted on one machine counts as PRIVATE; a
  record brought back from a delete sends again what the delete's cascade removed; take
  cuts links to records deleted here and waits for an unsent delete; a clash is retried
  by itself). Code + privacy review: 2 rounds each; round-1 blockers (un-hide after a
  delete, links lost on a restore, nested admin forms) fixed; round 2 privacy clean, the
  last code finding (an unsent delete) fixed without a 3rd round. Spec
  `docs/modules/sync.md` → Slice 5, plan `docs/plans/5-5-resolve.md`. Owner approved the
  fail-closed restore and exhaustive tables for small visibility spaces. **Done** on
  2026-12-02. Next: the slice 6 spec (backups), in a fresh session.
- Phase review (owner, 2026-11-25): whole-code review at the end of Phase 2, then after
  Phases 5, 8 and 10 (`docs/workflow.md`).

## Owner actions
- [ ] For real sync (slice 7, not needed yet): add `PV_SYNC_DIR` (a folder inside
      Google Drive for desktop) to `.env` on both machines.
- [ ] Optional now: first real run (README → "First run on a machine"): create the
      account, set the PIN, open admin with it. Admin has no vault data yet.

## Phase 1 — repo, harness, docs, runnable skeleton (done)
1. [x] Tools installed and recorded in `docs/tech-stack.md`.
2. [x] Git repo, ignore/attribute files, brief in `docs/`, GitHub repo
       `vhvkhangg/personal-vault` (private), pushed.
3. [x] Harness: settings, rules, skills, agents, hooks; Archify v3.2.0; Context7.
4. [x] Docs, ADR-0001..0007, Archify diagrams (system context, module dependencies).
5. [x] Django skeleton, `scripts/check.py`, GitHub Actions CI, CLAUDE.md commands.
6. [x] Independent review (code + privacy, 3 rounds), `/check` and CI green.

## Resume
After a usage-limit reset, say "tiếp tục" in the same session. In a new session run
`/resume`: it reads `CLAUDE.md` and this file, checks `git status` and `git log -5`,
then continues the first unchecked step.
