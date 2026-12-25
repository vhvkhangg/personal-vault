# Taking an old version back

**Goal.** On the page of S9a that shows one record then and now, "Lấy lại" puts the old content back into a record that is still here (the trash included), with a choice per row. It uses the rows of the choice per field in a conflict (built 2026-12-25),
`with_fields_of`, `check_edited` and `_rows.html`.

**Read:** `docs/modules/sync.md` → "Looking into a backup (S9a)", "Taking an old version back (S9b)", "Choosing per field"; `docs/privacy.md` → "Mode of a request"; `.claude/rules/*.md`. Code: `sync/old_versions.py`, `sync/admin_old_versions.py`,
`sync/services/resolve.py`, `vault/replica.py`, `users/middleware.py`, `users/services.py` (`is_still_private`).

## Change
- **`shared/privacy.py`**: `still_private(request) -> bool` calls what the middleware left on the request (`STILL_PRIVATE_ATTR`); nothing there means `False`. `users/middleware.py` sets it to a call of `is_still_private` for this request, and uses it itself.
- **`sync/old_versions.py`**: `OldVersion` gains `can_take_back`, `why_not` (an enum: `CONFLICT`, `NSFW_THEN`, `NSFW_THEN_IN_TRASH`, `NSFW_LINK_THEN`, `NSFW_TAG_THEN`, `NOTHING`), `conflict_id`, `has_lost_links`, `rev`, `is_nsfw`, `is_in_trash`. The rows get their choices with
  `never_asked` = the columns the spec lists (one constant here). "Hidden then, not now": an entry by its own mark; another record when an entry it links had the mark in the backup and none it links has it here; a tag (or a group: any of its tags) that in the backup
  is on an NSFW entry and on no entry without the mark outside the trash, whatever holds now: its new rev would count as a name given here and show it.
  `lost_nsfw_mark` keeps its meaning for a gone entry.
- **`sync/services/take_back.py`** (new; layer and allow-lists for `vault.replica` and `sync.records` in `pyproject.toml`): `take_back(opened: OpenBackup, entity, entity_id, *, picks: Mapping[str, Side], seen: SeenNow, mode, still_private: Callable[[], bool], now)`.
  `SeenNow`: rev and mark. It refuses any mode but PRIVATE first, then opens the transaction, asks `still_private()` first inside it, and checks what the spec lists, in its order. The record here now is the base,
  the choices picked `there` come from the backup; `deleted_at` empty, `updated_at` = `now` for an entry; `prepare_received` with the rev here, links as in `_write_there` (known as deleted: cut; else missing: refused), `check_edited`, `write_chosen` with a new rev,
  `vault.record_change(base_rev=<the rev that was here>)`. The mapping of links, clashes and refusals is shared with `resolve.py`, not copied; the texts are this page's.
  What decides whether it can be taken back is one function, used by the page and again inside the transaction. Errors: `TakeBackError` with `public_message`; `PinEnded`: the view redirects to its own address, and the middleware leads from there to the PIN page and back.
  `old_versions` is above `services` in the layers: what both need (the never-asked columns, the choices, "hidden then") lives in `comparison.py`.
  The mark never changes here, so no hook of `mark_hooks` runs.
- **`sync/admin_old_versions.py`**: `record_view` takes a POST too, at the same address, so the way back from the PIN page holds; `_only_with_pin` renders only a `TemplateResponse` and hands on a redirect. The backup again through `open_backup`, `BackupError` as on the page. A refusal shows the record's page with its text and the
  owner's choices; success is a redirect with "Đã lấy lại bản cũ." to the record's own page (`_own_page`), else to this one.
- **Template** `old_record.html` with `_rows.html` (here the backup stands on the left, on the conflict page this machine: the partial gets the order of both cells and titles); the sentences of the spec; `old_backups.html`: "Trang này chỉ để xem, không thay đổi gì." goes.
- Guards: `test_architecture.py`, `test_outbox_complete.py` (`take_back`), the canary's `sync_old_record` (a POST too).

## Tests first (one line per rule)
1. The two walk-throughs of the spec, through the page, with the outbox change (`base_rev` = the rev that was here) and the laptop applying it without a conflict; also with a change not sent yet.
2. Every synced kind of record, changed since the backup: taken back whole, it equals the backup but for the never-asked columns (one test over the record table; a kind without an example fails).
3. Never asked, each alone: NSFW now and not then stays NSFW, and its old text does not show in PUBLIC, the search or the AI's index; place; `created_at`; a currency's `minor_units`; live now and in the trash then stays live.
4. In the trash now: comes out, with and without other differences; "Bây giờ" on every row still takes it out.
5. Each row of "No button, and why": the text, no button, and a POST that writes nothing.
6. Hidden then, not now: an entry; one in the trash; a credit, a relationship and a collection item of an entry that lost its mark; an account whose holder was NSFW can still be taken back; a tag and a group
   that were only on NSFW entries, one that was on both, one that was on an NSFW entry and a trashed normal one.
7. The PIN: without it the PIN page and nothing read; ended between the page and the write (the lock in another tab, ten minutes): nothing written, the PIN page; `mode=PUBLIC` refused by the service; `still_private` is `False` for a request without the middleware.
8. Seen: the rev changed, the mark changed (`mark_nsfw` leaves the rev), a conflict opened meanwhile, purged meanwhile, a choice missing or unknown: nothing written.
    A lock in another tab after a save that worked: the PIN page, then this page again, saved once.
9. Links gone: a tag dropped, a holder emptied, a platform refused, one neither here nor known as deleted refused with its own text; "(đã mất)" and its sentence on the page.
10. Module rules with their text: a wallet's first day after its entries; a ledger entry in a wallet closed since; two tags of a group that became "chỉ chọn một"; a clash (a tag's name, an account's ID, a second main picture).
11. After a refusal the choices stay; after a stale page they start again.
12. Error reports, messages, addresses and logs hold no value (`test_old_pages.py` has the pattern); the canary with the PIN as the positive control.

**Checks:** pytest `-n auto -q` on `backend/apps/sync backend/apps/users backend/apps/vault backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_outbox_complete.py`, the canary with `-k "sync or old or admin"`, then the
static steps of `scripts/check.py`.
**Approved:** the design (owner, 2026-12-24). No model, no migration, no dependency, no change of the sync format.
**Real situations behind the parts:** a wrong edit or delete noticed days later (ordinary); an NSFW mark taken off since the backup; the PIN ending while the page is open (ordinary).
**Done when** the tests pass and no page says that a record still here can only be looked at.
