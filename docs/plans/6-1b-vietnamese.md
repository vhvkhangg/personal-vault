# Plan 6.1b — Vietnamese for the older modules

Spec: [modules/finance.md → Slice 1b](../modules/finance.md). Every text to write is in
the spec (Labels, Messages, Commands, walk-throughs); copy it exactly. Only words change:
no stored value, visibility rule or sync format.

## Goal
What the owner reads in admin and the commands of `vault`, `users`, `fiction`, `film`,
`people`, `portability`, `sync` (and finance's leftovers) is Vietnamese, with familiar
English words kept as the spec lists; a guard test keeps every later module the same.

## Approved ask-first items (owner, 2026-12-13)
- New folder `backend/locale/vi/LC_MESSAGES/` (`django.po` and the compiled
  `django.mo`, both committed).
- State-only migrations in every app (`AlterField`, `AlterModelOptions`,
  `AlterConstraint`): no SQL, no data change. No dependency, no privacy-rule or
  sync-format change; if the work seems to need one, stop and report.

## Settled with this plan
- **Labels live on the models** (`verbose_name`, `help_text`, `Meta.verbose_name(_plural)`,
  choice labels, `AppConfig.verbose_name`), so forms, columns and filters reuse them.
  Shared fields once: `Entry` and `Work` in `vault/models.py`. Declared admin form fields
  get an explicit `label` (`NamedEntryForm.name` "tên"). `SyncOperation` gets the labels
  "tạo / sửa", "xóa hẳn" and `OPERATION_LABELS` goes (use `get_operation_display`).
- **One text per rule**: when a constraint and a service state the same rule, the text
  is a constant in that app's `models.py` (e.g. `WORK_YEAR_MESSAGE`, `RATING_MESSAGE`)
  used by `violation_error_message` and the service's `public_message`. The admin kit
  uses `UnhideWaitsForHide.public_message` and `InvalidName.public_message` instead of
  its own copies. Tests import the constant or class attribute, never retype it.
- **Record labels**: `ENTITY_LABELS` moves from `vault/admin.py` to
  `apps.vault.selectors` as `RECORD_LABELS` plus `record_label(entity: str) -> str`
  ("Bản ghi khác" when unknown), with `"finance.category": "Danh mục"` added. The outbox
  admin and `sync.ConflictAdmin` use it for the column "loại bản ghi" and a
  `SimpleListFilter` titled "loại bản ghi" whose lookups are `RECORD_LABELS` items
  (replacing `list_filter = ["entity"]`).
- **Django's catalogue**: `LOCALE_PATHS = [BACKEND_DIR / "locale"]` in `base.py`.
  `django.po` header `Language: vi`, `Plural-Forms: nplurals=1; plural=0;`. It holds
  the set of rule 5 (see the test below for how it is computed), translated in the
  style of Django's own vi catalogue and the spec's terms; plural texts as
  `msgid`/`msgid_plural`/`msgstr[0]` ("Please correct the error below." → "Hãy sửa lỗi
  bên dưới.", the action button "Run" → "Chạy"); also "Log out" → "Đăng xuất" so the two
  logout texts match. Keep an English word where the spec keeps one.
- **`scripts/compile_messages.py`** (stdlib only, ~80 lines): parses the
  `.po` (msgctxt, msgid, msgid_plural, msgstr, msgstr[n], continued lines, C escapes;
  skips fuzzy and untranslated entries) and writes a GNU `.mo` with keys sorted (same
  bytes for the same `.po`). `--check` builds in memory and exits 1 with "django.mo is
  stale: run uv run python scripts/compile_messages.py" when it differs from the file.
  New gate step `messages` (in `--fast` too) runs `--check`.
- **Finance leftovers**: `WALLET_DATE_REQUIRED = "Cần ngày bắt đầu."` is the admin date
  field's `required` message on change; the currency filter's lookups read
  "VND · Đồng Việt Nam" (code, middle dot, `name_vi`).
- Out of scope, untouched: logs, OpenAPI summaries, programmer-error `ValueError` /
  `TypeError`, 422 field details, Django's own command options.

## Files and functions
1. `apps/*/apps.py`: verbose names (vault "Dữ liệu chung", users "Đăng nhập").
2. `apps/*/models.py`: labels, help texts, choice labels, `Meta` names, message
   constants, `violation_error_message` on every constraint (finance's too:
   its `public_message` texts). `users.User.Meta` "tài khoản đăng nhập" (both).
3. `apps/*/migrations/`: one state-only migration per app from `makemigrations`.
4. Services (`vault/services/*`, `vault/selectors/visibility.py`, `fiction`, `film`,
   `people/services/*`, `portability/selectors.py`, `sync/bundle.py`,
   `sync/services/setup.py`): the spec's `public_message` texts. `users/api.py`: its
   four messages.
5. Admin: `vault/admin.py` (tag column "nhóm", outbox through `record_label`),
   `vault/admin_kit.py`, `sync/admin.py` (conflicts), `finance/admin.py` (leftovers),
   any admin column or filter still without an explicit Vietnamese text.
6. Commands (`vault`, `users`, `sync`): `help`, argument `help`, prompts, output as the
   spec; `restore_backup` gets help on its four arguments.
7. `backend/locale/vi/LC_MESSAGES/django.po|.mo`, `config/settings/base.py`,
   `scripts/compile_messages.py`, `scripts/check.py` (step `messages`).

## Tests first (one line per rule)
- `backend/tests/test_owner_text.py`, over every app in `apps.*` (finance included):
  app `verbose_name` set (not Django's default from the label); every model's
  `verbose_name` and `verbose_name_plural` in `_meta.original_attrs`; every field that
  is editable or named in a registered `ModelAdmin`'s `list_display`, `list_filter`,
  `fields` or `readonly_fields` has `verbose_name != name.replace("_", " ")`; every
  admin column method has a `short_description`, every `SimpleListFilter` a `title`,
  every declared admin form field a `label`.
- same file: every class in `apps.*` (non-test modules, imported with `pkgutil`) with a
  string `public_message`, every constraint's `violation_error_message`, every command's
  `help` and the help of the arguments it adds contain a Vietnamese letter with a
  diacritic and end with "."; constraint messages differ from Django's default.
- the spec's Labels list as a table test: model and app names, field → label and help
  text, choice labels.
- catalogue: the set = msgids of Django's `en` `.po` for `contrib/admin` and `conf`
  (parsed from the installed Django; references in `conf/global_settings.py`,
  `views/templates/` and `tasks/` excluded) whose `vi` entry is missing, empty or fuzzy,
  plus "Log out"; under `translation.override("vi")` each translates to something
  other than the English (plural through `ngettext`, contexts through `pgettext`); a
  short allowlist for texts equal in both languages (", ", "IPv4"…), each with a reason.
- `compile_messages`: a `.po` with a plural, a context, a fuzzy entry and an escape
  compiles to a `.mo` that `gettext.GNUTranslations` reads back; two builds are equal;
  `--check` fails on a stale file.
- `record_label` covers `vault.entry` and every RECORD entity of `SYNC_TABLE`; unknown →
  "Bản ghi khác".
- walk-throughs (spec → How the owner uses it): fiction year 3000 shows "Hãy sửa lỗi bên
  dưới." and `WORK_YEAR_MESSAGE`; person height 10 and 31/02; tag group delete with tags
  and "Chỉ chọn một" with a doubled entry; a changelist shows "Chạy" and the delete
  confirmation has no English sentence; outbox and conflict lists show "Bản ghi chính",
  never `vault.entry`; `reset_pin` prompt, refusal and done texts; wallet date emptied →
  "Cần ngày bắt đầu."; currency filter "VND · Đồng Việt Nam".
- every message and command output the spec lists is asserted where it is raised or
  printed (update the existing tests that assert the English texts).
- migrations: `sqlmigrate` of each new migration prints no SQL statement; the existing
  forward/back-to-zero test passes; the canary scan passes unchanged.

## Risks
- Many existing tests assert English texts: change them to the constants, not new
  copies. A test that checks a privacy rule keeps checking the rule, only the words move.
- Python's gettext keys plural entries by `(msgid, n)`: an entry written as singular
  does not fix a plural lookup; the catalogue test uses `ngettext` for those.
- A Django upgrade adds untranslated texts: the catalogue test fails on purpose
  (`/version-check` then updates `django.po`).

## What the owner can use
Admin and the commands read as Vietnamese, the familiar English words kept: every field,
column, filter, help text, error and confirmation; Django's own buttons and messages too.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; no
English text from the survey is left on an owner screen; the spec and this plan match.
Claude updates `docs/owner-guide.md` (mode words, `reset_pin`) when closing the slice.
