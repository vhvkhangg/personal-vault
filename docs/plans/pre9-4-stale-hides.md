# Plan pre9-4: stale forms, image hides, hides lost to a delete

**Goal.** Fix findings A1 (admin half), A2 and C5 of `docs/plans/pre9-review.md`. The specs
are updated already; read only the headings named in each part. For each part: failing
tests first, then the smallest change. No new dependency, no change of the sync format, no
migration. Vietnamese texts come word for word from the specs.

## 1. A stale admin form saves nothing (A1)
Spec: `vault.md` → A form opened before a change.
- `vault/admin_kit.py`: one function computes the token of the rows a form shows (a SHA-256
  over each row's id, rev and, where the model has them, `nsfw`, `sensitivity_override`,
  `is_private`); one admin mixin adds the hidden field on change forms, compares it in the
  form's validation and refuses with the spec's text. The values come from the row as read
  inside the save's transaction (IMMEDIATE), never from the POST.
- The mixin serves **every** admin class that can change a synced record: the entry admins
  (through `EntryAdminMixin`), `Category`, `LedgerEntry`, `Media`, `Tag`, `TagGroup` and the
  reference rows. The collection form's token also covers its items (note, order, added or
  removed rows).
- A missing or malformed token on a change is stale. Adding has no token. The page that
  comes back keeps what was typed and the old token.
- A new architecture-style test walks the admin registry: an admin that allows changing a
  model with a `rev` and lacks the mixin fails.
- Tests, per kind of form: another edit between opening and saving → refused, nothing
  written, no outbox change, the typed text still in the page; the same for a sync apply,
  and for a hide stamped without a new rev (the hide stays); name, tag and favourite
  changes count; saving twice with "Lưu và tiếp tục chỉnh sửa" works; a feed fetch does not
  make its source stale; a collection item changed, added, removed or moved elsewhere.

- While there: the comment "Deleting moves to the trash (vault)…" in `admin_kit.py` belongs
  above `get_deleted_objects`, not above `format_delete_refusal`.

## 2. An image's hide wins at once (A2)
Spec: `sync.md` → Slice 4 (the hide rule) and Slice 5 (Never un-hide by resolving),
`media.md` → Privacy notes.
- `vault` stays free of `media`: a registry by record type (Pattern: Registry, next to
  `hide_guards.py`) gives, for a type with its own private flag, how to read the flag from a
  received row and how to set it here. `media` registers images: private on, main image off,
  in one update, rev unchanged.
- `vault/replica.py`: `hide_as_there`, `received_hide`, `confirmed_received_hide`,
  `apply_hide`, `stamp_pending_hide`, `hide_entry` and `write_chosen` serve entries and
  registered types through one path. `write_chosen` sets the flags **before** the row is
  written, so `media_primary_not_private` and `media_one_primary` hold.
- Waiting bundles: `pending_hides` and `taken_hides` (local JSON, not the sync format) keep
  a bare id for an entry and `<entity>:<id>` for another type; one pair of functions builds
  and reads the key. `verified_hides`, `enforce_pending_hides`, `_settle_bundle_hides` and
  the four users in `lost.py` go through it. A row stored before this change still reads.
- `media.change_media` refuses to un-hide an image that waits for a hide.
- Tests: every combination of (here public, public main image, private) × (there private,
  public, deleted) × (keep here, take there) ends hidden when either side was hidden or
  deleted; the hide applies on receipt of a conflict, a clash and a missing link, with the
  rev unchanged, and PUBLIC mode then gives 404 for the image and its small picture; a
  bundle that waits (cannot apply), then applies, is given up, or is replaced after a loss;
  another image already main; un-hide refused while waiting, allowed afterwards. Extend the
  hypothesis or full-matrix tests that exist for entries instead of copying them.

## 3. A delete there hides what was edited here (C5)
Spec: `sync.md` → Slice 4 (the hide rule).
- When a received tombstone becomes a conflict, the record here is hidden at once, as
  `_keep_hidden` already does when resolving.
- Tests: hide, trash and purge there before a push, edit here → hidden here at once, rev
  unchanged, the conflict still open; "Giữ bản máy này" keeps it hidden on both; "Lấy bản
  máy kia" deletes it; the same for an image; other record types (tag, ledger entry) are
  untouched; a delete that applies cleanly hides nothing else.

## Approved by the owner (2026-12-21)
An entry or image set Riêng tư on the other machine hides at once even while a conflict or
gap waits; the rest of the list. Bundles behind a missing number stay for group 3 (C6).

## Checks to run
Each app's tests in a run of its own, so one that hangs is seen at once (the skill names the
tests that cannot run in the sandbox). The tests of `vault`, `sync`, `media`, `collection`, `finance`, `feed`, `knowledge`,
`location`, `fiction`, `film`; `backend/tests/test_architecture.py`, `test_owner_text.py`,
`test_outbox_complete.py`; the canary with `-k` on media, and its self-tests; then
`check.py --only format`, `lint`, `types`, `imports`, `migrations`, `messages`.

## Done when
Every test line above exists and passes, and no other test had to be weakened; name each
existing test you changed and why (admin tests that POST a change form need the token: give
them one shared helper that reads it from the page).
