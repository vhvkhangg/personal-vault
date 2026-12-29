# Plan: "Nằm trong bộ sưu tập" on every entry's page

**Goal**: the page of a story, film, place, note… says which collections hold it, with links.
Spec, read first: `docs/modules/small-gaps.md` → 3. Collections → "Held in", API (`/api/entries/{id}/collections`), Privacy; `docs/modules/collection.md` → NSFW, Reads. No model, no migration, no dependency.

## Code
- `collection/selectors.py`: `HeldIn(id, name, filled)` and `collections_holding(entry_id, *, mode) -> list[HeldIn]`: the entry by `vault.get_entry` (hidden, trashed, missing → not found), then the collections of `item_rows(mode=mode)` with it, by `vietnamese_sort_key` of the name, then id. `filled` is False for all until the next plan. Two queries at most, whatever the number.
- `vault/entry_boxes.py` (Pattern: Registry, as `mark_hooks`): a module registers one read-only box for every entry's edit page: a title and `Callable[[Entry, PrivacyMode], str]` (safe HTML made with `format_html`). `vault` imports no module.
- `vault/admin_kit.py`, `EntryAdminMixin`: the registered boxes as read-only lines at the end of the last fieldset, after the module's own fields and before NSFW, only on the page of a saved entry, in both modes, also on pages that are read-only altogether (articles). Not on the add page, not in the list.
- `collection` registers "Nằm trong bộ sưu tập": the names as links to the collection's page, separated by ", "; none: "—". On a collection's own page the box is absent (a collection holds no collection): the callable answers None and the kit leaves the line out.
- API: `GET /api/entries/{id}/collections` → `[{id, name, filled}]`, a router of `collection` (`vault` may not import it), 404 as for the entry itself. Under `/api/nsfw/` as the other detail addresses.

## Tests first
- None, one, several (order "Ăn", "ăn", "Bánh", "Đọc"); the same entry in two; a trashed collection and a trashed entry; restored.
- Marks: a normal entry never names an NSFW collection, in both modes, also with a mixed row left by two machines; an NSFW entry with the PIN names its NSFW ones; without it 404. A hypothesis property or all combinations of mark × mark × trash × mode.
- The box on the page of every kind that uses `EntryAdminMixin` (one test over the admin registry, so a new module is covered), absent on the add page and on a collection. A name with `<b>` is escaped.
- Saving a page with the box changes nothing; adding the entry to a collection meanwhile does not make its page stale.
- API: the answer, 404s; canary probes for the address (positive control under `/api/nsfw/`) and for the edit pages; architecture and owner-text tests.

## Checks to run
`backend/apps/{collection,vault}/tests`, the admin tests of the other modules, `backend/tests/test_architecture.py`, `test_owner_text.py`; the canary scan with `-k collection`; the light `check.py` steps.

## Done when
A story in two collections shows both names on its page, and each opens. A behaviour the spec leaves open: stop and report.
