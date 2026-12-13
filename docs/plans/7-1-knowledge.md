# Plan 7.1 — Notes (`knowledge`)

Spec: [modules/knowledge.md](../modules/knowledge.md). Every rule, label, text and
walk-through is there; copy the texts exactly. New module recipe:
[adding-a-module.md](../adding-a-module.md); template app: `apps/fiction` (files) and
`apps/people/services/people.py` `create_person` (a plain `Entry` with NSFW/override).

## Goal
The owner adds, edits, renames, tags, stars, finds and exports notes in admin (Ghi chú)
and through `/api/notes`, with PRIVATE notes absent in PUBLIC mode.

## Approved ask-first items (owner, 2026-12-13)
- The new app label `knowledge` (brief §6.1, permanent, ADR-0001).
- The insert-only data migration seeding the tag group "Chủ đề" (`/migration-review`).
- Nothing else: no dependency, privacy-rule or sync-format change. If the work seems to
  need one, stop and report.

## Settled with this plan
- App `apps/knowledge`: `apps.py` (verbose name "Ghi chú"; `ready()` registers the kind
  `public_by_default=True`, the search source, the exporter, as `fiction/apps.py`),
  `models.py`, `services.py`, `selectors.py`, `search_sources.py`, `exports.py`,
  `displays.py`, `schemas.py`, `api.py`, `admin.py`, `migrations/0001_initial.py`,
  `tests/` (`factories.py`, `test_notes.py`, `test_notes_http.py`, `test_notes_admin.py`).
- `Note(Entry)`: `body = TextField("nội dung", blank=True)`; `NOTE_BODY_MAX = 200_000`;
  `Meta.verbose_name = verbose_name_plural = "ghi chú"`.
- `services.clean_body(text) -> str`: NFC, `\r\n` and `\r` → `\n`, `strip()`, length
  ≤ `NOTE_BODY_MAX` else `InvalidNoteBody` (a `VaultError`, `ValueError`; the spec's
  message). Also used by the admin form's `clean_body`.
- `create_note` / `update_note` as the spec; `update_note` compares the cleaned body
  with the stored one and writes nothing when equal.
- `selectors.list_notes(*, mode, tag_ids=(), favorite: bool | None = None)`:
  `Note.objects.order_by("-updated_at", "-created_at", "-id")` → `entry_rows`.
  `get_note` as `get_fiction`.
- `displays.excerpt(body) -> str`: whitespace runs (line breaks included) → one space,
  first 80 characters, `"…"` appended when cut, `"—"` when empty.
- Export module key `notes`, title "Ghi chú"; "Cập nhật" `dd/mm/yyyy` from
  `timezone.localtime(updated_at)`; `private` from `annotated_sensitivity` as fiction.
- API: router at `/notes` in `config/api.py`; list with `LimitOffsetPagination` and
  query `tags: list[UUID]`, `favorite: bool | None`; `NoteOut` extends the vault
  `EntryOut` with `body`; `NoteIn {names, body="", nsfw=False, sensitivity_override=None}`;
  `NotePatch {body}` (only keys sent reach `changes`, as fiction's PATCH).
- Vault, `services/names.py`: `rename_entry(entry_id, *, mode, now, text)` (the three
  cases of the spec; reuse `_make_primary`, the `add_name` cleaning, `remove_name`'s
  delete; one `save_with_stamp`, then `ensure_still_visible`; no write when the cleaned
  text equals the primary's text).
- Vault, `services/tags.py`: `OneTagPerGroup(VaultError)` with the spec's message;
  `check_tag_choice(tag_ids, *, mode)` (resolves each id with `get_tag`, refuses two of
  one single-choice group); `set_entry_tags(entry_id, tag_ids, *, mode, now)` (check
  first, then the diff against the entry's tags **this mode sees**, one stamp if
  anything changed; the same PUBLIC-mode guards as `tag_entry`/`untag_entry`). Export
  all three from `services/__init__.py`.
- Vault, `admin_kit.py` (Pattern: none; shared pieces the note admin uses first):
  - `TitledEntryForm(NamedEntryForm)`: the name field shown and required on edit too,
    prefilled from the primary name, validated by the same rule on edit.
  - `entry_tag_choices(*, mode)`: grouped choices `[(group name, [(tag id, tag
    name)…])…]` from `selectors.list_tag_groups(mode=mode)`; the form's `tags` field is
    a `MultipleChoiceField` with `CheckboxSelectMultiple`, built in the admin's
    `get_form` from the request's mode, initial = the entry's visible tags; its
    `clean_tags` calls `check_tag_choice` and turns `OneTagPerGroup` into the field
    error.
  - `TagFilter(SimpleListFilter)`: title "tag", parameter `tag`, lookups "Nhóm · Tag"
    for the request's mode, queryset `entry_rows(qs, mode=…, tag_ids=[id])`; a value
    that is not a visible tag id gives an empty list.
  - `EntryAdminMixin.save_entry_extras(request, obj, form)`: when changed, title →
    `rename_entry`, tags → `set_entry_tags`, `favorite` → `set_favorite`.
- `knowledge/admin.py` `NoteAdmin(EntryAdminMixin, …)`: fields Tiêu đề (`name`), Nội
  dung (`Textarea(rows=20)`), Tag, Yêu thích, NSFW, override; `get_queryset` =
  `list_notes(mode=request_mode(request))`; list columns and filters as the spec
  (`TagFilter`, `favorite`); `save_model` create → `create_note` then
  `save_entry_extras` (tags, favourite); edit → `update_note` (body), then
  `save_entry_extras`, then `save_sensitivity`. No rating anywhere.
- Vault migration `0019_seed_topic_group.py`: fixed id (generate one UUIDv7 now and
  write it as a literal), name "Chủ đề", `single_choice=False`, `position` = max + 1,
  `rev=SEED_REV`; `get_or_create` on `normalized` like `0007_seed_tags`; reverse deletes
  it only when it has no tags. `apps.get_model` only.

## Files and functions (outside the new app)
1. `config/settings/base.py` `INSTALLED_APPS`; `config/api.py` the router;
   `pyproject.toml` import-linter `containers` gains `apps.knowledge`.
2. `apps/vault/services/names.py`, `tags.py`, `__init__.py`; `apps/vault/admin_kit.py`;
   `apps/vault/migrations/0019_seed_topic_group.py`.
3. `backend/tests/test_outbox_complete.py`: `SYNC_TABLE` `"knowledge.note": ENTRY`; the
   service list gains `create_note`, `update_note`, `rename_entry`, `set_entry_tags`.
4. `backend/tests/canary/factory.py` (PRIVATE notes: NSFW and override, `CANARY-PRIVATE`
   in title and body) and `probes.py` (every `/api/notes` route, writes included).
5. `backend/tests/test_api.py` OpenAPI paths; `test_architecture.py` if a list of apps
   needs the new one.

## Tests first (one line per rule)
- body: NFC; CRLF and CR → LF; trimmed; empty allowed; 200 000 ok, 200 001 →
  `InvalidNoteBody` with the spec text.
- create: names required, first primary; PUBLIC mode refuses NSFW / PRIVATE override /
  PUBLIC pin; PRIVATE mode creates them; outbox row recorded.
- update: only `body` (other key refused); same body or `{}` → no write, same `rev`;
  hidden, trashed, missing → not found.
- list: updated desc then created desc; tag filter (AND, vault rule); favourite filter;
  hypothesis: PUBLIC list == list after deleting hidden notes.
- search: by body, by title; after `rename_entry` the old title no longer finds it;
  a PRIVATE note's body never in PUBLIC module search. Dedup kind `knowledge.note`.
- `rename_entry`: case-only change keeps the name row; equal to an alias → alias becomes
  primary, old primary gone; new text → new primary (old's language), old gone; same text
  → no write; invalid text → `InvalidName`; hidden entry → not found.
- `set_entry_tags`: adds, removes, no change → no write; two tags of "Kết thúc" →
  `OneTagPerGroup` and nothing written; a tag hidden in this mode is neither removed nor
  revealed; unknown tag id → not found.
- export: columns and order; body on one line; date format; PUBLIC file without PRIVATE
  notes; no rating column.
- admin: walk-throughs 1–4 (list row values, excerpt rules, ★, `dd/mm/yyyy HH:MM` Vietnam
  time, rename, tag message under the field with nothing saved); `TagFilter` offers only
  visible tags; no rating field; delete → trash; writes only through services.
- seed: group exists with the fixed id and `SEED_REV`; migrate twice harmless; reverse
  removes it only when it has no tags.
- canary scan over the new probes; owner-text checks pass for the new model and forms.

## Risks
- `admin_kit` is shared: keep `NamedEntryForm` and `EntryAdminMixin` behaviour unchanged
  for the existing admins (their tests must stay green untouched).
- The admin edit calls several services; each runs in the admin's transaction, so a
  later refusal rolls back the earlier writes. Validate tags in the form, before
  `save_model`.

## What the owner can use
Ghi chú in admin: write, rename, tag, star, filter and find notes; `notes.md` export.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the spec
and this plan match. Claude updates `docs/owner-guide.md` (Ghi chú), `vault.md` (the two
services, the seed) and the data-model diagram when closing.

## Review
Round 1 (2026-12-13). Findings checked against the code; fix all three, gate green, commit.

1. **Blocker**: `backend/apps/knowledge/admin.py:101-107`. `get_form` writes `choices`
   and `initial` on `form.base_fields["tags"]`, which is the same `Field` object as
   `NoteForm.declared_fields["tags"]` (Django's form metaclass copies the dict, not the
   fields; `self.fields` is deep-copied only per instance). Failure: the owner edits a
   note tagged "Ẩm Thực", then opens Ghi chú → Thêm: "Ẩm Thực" is ticked; saving with it
   ticked leaves `tags` out of `changed_data` (posted value = stale `initial`), so
   `set_entry_tags` never runs and the new note has no tag. Fix: never write to
   `base_fields`; set the per-request choices and initial on the form instance in
   `__init__` (`self.fields["tags"].choices = entry_tag_choices(mode=self.mode)`; when
   editing, `self.initial.setdefault("tags", [visible tag ids])`); `get_form` only sets
   `mode`. Test: GET a tagged note's change page, then GET the add page → no tag ticked;
   POST an add with that tag → the tag is saved.
2. **Important**: `backend/apps/knowledge/admin.py:51-58, 73-79, 96-108`. The spec puts
   "the grouped tag field" in `vault.admin_kit` (Deferred: "the kit pieces are ready"),
   but the field, `clean_tags` and the setup live in `NoteForm`/`NoteAdmin`; the next
   entry admin would copy them (and finding 1). Fix with finding 1: a
   `TaggedEntryForm(TitledEntryForm)` in `admin_kit` with the `tags` field, `clean_tags`
   (`check_tag_choice` → field error) and the per-instance setup, `mode` set by the
   admin's `get_form`; `NoteForm` extends it; add the name to the admin_kit allow-list in
   `backend/tests/test_architecture.py`.
3. **Important**: `backend/apps/knowledge/tests/test_notes.py:170-190`. The spec asks for
   the tag and favourite filters under the hypothesis property; the property only checks
   `list_notes(mode=PUBLIC)` with no filter. Fix: draw `favorite` per note and tag each
   note with one seeded tag ("1v1"); compare `list_notes(mode=PUBLIC, favorite=f,
   tag_ids=[tag])` before and after deleting the hidden notes for `f` in `(None, True,
   False)`.

Nits (once, no loop): `admin_kit.py:69-73` `TitledEntryForm.name` lost
`max_length=NAME_MAX_LENGTH` (no `maxlength` on the box; the rule itself still holds);
the canary notes have no PRIVATE alias and none in the trash (other modules' probes cover
the shared helpers). Spec texts corrected by Claude: tags read "Ẩm Thực" (the vault
capitalises tag words), and the API detail keeps the shared `rating` field.
