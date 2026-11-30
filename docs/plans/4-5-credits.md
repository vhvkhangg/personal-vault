# Plan: Phase 4 · slice 5 · Credits and "Chuyển thể từ"

Spec: [modules/people.md](../modules/people.md) → Slice 5. Owner approved 2026-11-30.

## Goal
Authors, directors and cast become links to people; a film points to its source story;
the typed text is converted once and its columns dropped.

## Steps (each ends green and committed)
1. `refactor(people)`: `selectors.py` (~470 lines) becomes a package (people,
   accounts, check), names re-exported from `__init__`; no behaviour change.
2. `Credit` model and migration; `CREDIT_KINDS` (story and film kinds → roles);
   services `add_credit`, `update_credit`, `remove_credit`, `credit_new_person`;
   selectors `list_credits`, `list_person_works`, `credited_work_ids`; `person` filter
   on the fiction and film lists.
3. `Film.adapted_from` with the source rules (story through `fiction.selectors`,
   PRIVATE-mode change, resend writes nothing); `adapted` filter; `list_adaptations`.
4. API endpoints and schemas; admin (credits on work pages, credit page, source picker,
   person's works); export columns; search documents without typed names.
5. Conversion: a data migration in `people` calling a plain function (split, match,
   create with the work's visibility; reverse joins back), then migrations in `fiction`
   and `film` dropping `creators_text` and `cast_text`.
6. Canary records and probes; full gate; code and privacy review; docs (fiction.md,
   film.md, vault.md, portability.md lose the typed fields).

## Tests first
`people/tests/test_credits.py` (roles per kind, unique, order, ends by mode, revs,
new person and its sensitivity, property test of visibility), `film/tests/` for the
source rules and filters, `people/tests/test_conversion.py` (splitting, matching,
sensitivity, forward and back), API, admin, export.

## Risks
- `people` must not import `fiction` or `film`, and `film` must not import `fiction`
  models: kinds are strings, checks go through selectors (architecture test).
- The conversion runs on real data once: it never makes a PUBLIC person from a hidden
  work's text, and is reversible (estimate: few works so far).
- Dropping `Work.creators_text` touches the shared Work field list, schemas, admin,
  exports and the search sources of both work apps.
