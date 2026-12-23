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
- **Marking a collection**: only while it holds no item (trashed entries' items count): "Lấy hết các mục ra trước khi đổi dấu NSFW của bộ sưu tập."
- A mark that arrives by sync writes nothing else here: the other machine's deletes come in the same bundles, and the reading rule covers the rest.
- **Order needs no PIN**: a collection has no hidden rows any more. A leftover mixed row keeps its place at the end. `CollectionOrderNeedsPrivateMode` goes.
- Import and export of collections: a normal export as today.

## Migration
None expected (no new column). Mixed rows of development data are only hidden by the reading rule.

## Tests first
1. Every combination of (collection mark, entry mark, mode): add, read, count, export, API.
2. Marking and clearing: memberships of the other kind go, those of the same kind stay; outbox deletes; one transaction (a failure rolls both back); the message.
3. A collection with items refuses the mark; an empty one takes it; without the PIN refused first.
4. Two machines: marked on one while the other adds the entry to a normal collection; after both syncs neither shows the mixed row.
5. Order without the PIN; property test with a leftover mixed row.
6. Canary: an NSFW collection, live and trashed, among the fixtures.

Run the focused tests of `collection`, `vault`, `sync` and the canary's collection probes, then lint, format, types, imports, messages; `--fast` once at the end.

**Done when** the tests pass and the owner can keep both kinds of collection in the admin.
