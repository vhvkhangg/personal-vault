# N3b — Normal and NSFW collections

**Goal** (owner, 2026-12-23): a normal collection holds only normal entries, an NSFW collection only NSFW ones; never mixed. Runs after N3a.

**Read first.** `docs/privacy.md`, `docs/modules/collection.md`, `docs/plans/nsfw-only.md`.

## Rules
- Collections become the fifth kind that can be NSFW (`register(…, can_be_nsfw=True)`): made and seen only with the PIN, and absent everywhere else like any NSFW entry.
- **Adding**: the entry must have the collection's mark, checked in the service. Otherwise "Bộ sưu tập thường chỉ chứa mục thường." or "Bộ sưu tập NSFW chỉ chứa mục NSFW." Without the
  PIN a hidden entry is "not found", as now. The admin's Mục list offers only entries with the collection's mark (a new collection saved with items: the box on the form decides).
- **Reading**: `item_rows` shows an item only when both ends are visible and have the same mark, in both modes. So a mixed row left by two machines never shows, counts or exports.
- **Marking an entry NSFW, or clearing it**, takes it out of the collections of the other kind, in the same transaction, each item a recorded delete. The vault asks through a registry by the
  model of `delete_guards` (`mark_hooks`); no import of `collection` in `vault`. The admin then says "Đã lấy mục này khỏi {n} bộ sưu tập.", nothing when n is 0.
- **Marking a collection**, or clearing it: only while its page shows no item, else "Lấy hết các mục ra trước khi đổi dấu NSFW của bộ sưu tập." Items its page does
  not show (the entry is in the trash, or a leftover mixed row) are taken out in the same transaction, each a recorded delete: the owner could not remove them.
- A mark that arrives by sync writes nothing else here: the other machine's deletes come in the same bundles, and the reading rule covers the rest.
- **Order needs no PIN**: a collection has no hidden rows any more. A leftover mixed row keeps its place at the end. `CollectionOrderNeedsPrivateMode` goes.
- Import and export of collections: a normal export as today.

## Small ones left by the N3a review
- A list opened with a filter it does not offer (`?nsfw__exact=1` reloaded after the PIN ended) answers a bare 400: `StaleFormMixin` sends the owner to the same list without
  filters instead, with the same answer for every filter not offered, hidden record or not.
- `vault.LinkedToNsfw`: "Ô này đang gắn với một mục NSFW. Nhập PIN rồi mở lại trang này để đổi." (a page made without the PIN stays so).
- Import without the PIN: the error of a Markdown file that could not be laid out ends with "Nhập PIN để xem tên file."
- The conflict page without the PIN leaves out the row "Thứ tự" of a credit (`position` is the stored number, not the rank shown elsewhere).
- `people/schemas.py`: the comment "a move needs the PIN" is no longer true.

## Migration
None expected (no new column). Mixed rows of development data are only hidden by the reading rule.

## Tests first
1. Every combination of (collection mark, entry mark, mode): add, read, count, export, API.
2. Marking and clearing: memberships of the other kind go, those of the same kind stay; outbox deletes; one transaction (a failure rolls both back); the message.
3. A collection with a shown item refuses the mark; an empty one takes it, also with a trashed entry's item, which goes; without the PIN refused first.
4. Two machines: marked on one while the other adds the entry to a normal collection; after both syncs neither shows the mixed row.
5. Order without the PIN; property test with a leftover mixed row.
6. Each small one above.
7. Canary: an NSFW collection, live and trashed, among the fixtures.

Run the focused tests of `collection`, `vault`, `sync` and the canary's collection probes, then lint, format, types, imports, messages; `--fast` once at the end.

**Done when** the tests pass and the owner can keep both kinds of collection in the admin.
