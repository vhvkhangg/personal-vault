# Plan: Phase 8 review fixes

Goal: fix what the Phase 8 whole-code review found before Phase 9 starts
(`docs/workflow.md` → Phase review). Reviewers: three `code-reviewer` runs (reader and
assistant; the Phase 6–7 modules; core and sync) and two `privacy-reviewer` runs. No
blocker and no privacy leak; seven important findings. No new dependency, no change to
the bundle format or a privacy rule. One state-only migration (item 7, approved here:
it only adds a help text). Specs: `docs/modules/assistant.md`, `reader.md`, `sync.md`,
`vault.md`, `finance.md`; Claude has already updated their texts to match the items
below, and fixed the doc drift the reviewers found.

Work in the order below, one commit per item (`fix(<app>): …` or `refactor(<app>): …`),
tests first. Done when every item and the nits you take are done,
`uv run python scripts/check.py` is green, and the report lists each nit you left with
its reason.

## Review

Round 2 (2026-12-20): items 1–7 of round 1 are fixed and checked (code-reviewer,
privacy-reviewer, gate). One important finding left, on item 3; the vault migration it
needs is approved here (state-only: it adds two Vietnamese field names).

### 1. important: the conflict page still shows English field names
`backend/apps/vault/models.py:48` (`created_at`) and `:51` (`deleted_at`) have no
`verbose_name`; `sync/selectors.py:281` labels every shown column with
`capfirst(column.verbose_name)`, so every entry conflict shows "Created at" and
"Deleted at", the second being the row that matters in a trash-vs-edit conflict.
`test_owner_text.py:96` skips fields that are not editable, and the conflict tests only
look for `_id`, `vault.` and `normalized`.
Fix (sync.md → Slice 5 → What the page shows):
- `verbose_name="tạo lúc"` on `Entry.created_at` and `verbose_name="vào thùng rác lúc"`
  on `Entry.deleted_at`, with a state-only `vault` `AlterField` migration (run
  `/migration-review`).
- In the same function: a `date` (not `datetime`) value reads "%d/%m/%Y"
  (`sync/selectors.py:252` shows ISO "2026-12-13" for the ledger's Ngày); another
  foreign key reads the target's first of `name`, `name_vi`, `code` (`:231-240` shows a
  UUID for a wallet's currency or a story's country), else the id.
- Every other field the page can show that still lacks a `verbose_name` gets one (the
  guard test below lists them).
Tests: a guard test over every synced model (the record table): each concrete field the
page shows (not in the left-out set) has an explicit `verbose_name`; an entry conflict
page shows "Tạo lúc" and no "Created at"; a ledger-entry conflict shows its date as
"13/12/2026" and its wallet's currency by its Vietnamese name.

### Nits (listed once; take the cheap ones, say which you leave)
- `vault/tests/test_entry.py:34-55`: add the PUBLIC-mode create with
  `sensitivity_override=Sensitivity.PRIVATE` (refused by `ensure_still_visible`), so a
  test fails if that call is dropped or moved after `add_names`.
- `sync/selectors.py:231-240`: `_foreign_name` reads `target._default_manager` without
  looking at `mode`; return the id when `mode is not PrivacyMode.PRIVATE` (second guard
  behind `get_conflict`). `:230`: one `dedup_primary_names` call per value; gather the
  ids of a record first.
- `people/services/people.py:3`, `accounts.py:3`: docstrings still name
  `vault.create_entry`.
- `assistant_eval.py:118`: use `is_relative_to` so a `DATA_DIR` inside the real data dir
  is refused too.
- `assistant/tests/test_vectors.py:82`, `:95`: inject a fake opener instead of
  monkeypatching `embedder._opener.open` (testing.md).
- Left from round 1 with Codex's reasons (no need to report them again): the extra
  canary probes, Dừng during the embed call, the RSS overall deadline, the double
  picture decrypt, code only tests use, the import message and row bounds, the note's
  unknown key.
