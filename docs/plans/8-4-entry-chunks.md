# Plan 8.4 — stories, films and places in the chunk index (`assistant`)

Spec: [modules/assistant.md](../modules/assistant.md) → Slice 4 (slice 3 rules stay).
Every rule, label and message is there; copy the texts exactly. Templates:
`vault.hide_guards` (registry), `vault/migrations/0009_search_index.py` (trigger),
`fiction/search_sources.py` (a module's own text), `portability/admin_views.py`
(`admin:{app}_{model}_change` from a kind), `backend/tests/canary/`.

## Goal
"Tìm trong vault" (admin and `POST /api/assistant/search`) also finds stories, films and
places by words and meaning, with a "Tìm trong" choice; their chunks follow every
change, local or received by sync, and vanish from PUBLIC search the moment the entry
becomes PRIVATE, is trashed or purged.

## Approved ask-first items
- Migration `assistant/0002`: two triggers (`RunSQL`, reversible `DROP TRIGGER`),
  depends on vault's latest migration. No data migration, no sync format change, no new
  dependency. `Chunk` stays NOT_SYNCED.
- API field change on `POST /api/assistant/search` (no client yet; owner OK 2026-12-16).

## Settled with this plan
- **`apps/vault/`**:
  - `index_hooks.py`: `IndexedEntry(id: UUID, kind: str, live: bool, sensitivity:
    Sensitivity, title: str, other_names: tuple[str, ...], tags: tuple[str, ...])`
    frozen; `Hook = Callable[[IndexedEntry], None]`; `register(hook)` (no duplicates),
    `hooks()` (tuple). Pattern comment: Registry + Observer.
  - `internal.names_of(entry_id) -> list[str]` (texts, primary first, then by `id`).
  - `indexing.index_entry`: after `replace_document`, build `IndexedEntry` (`live` =
    `deleted_at is None`, `sensitivity` = `effective_sensitivity(entry)`, `title` =
    primary name or `""`) and call every hook. Purged entry: return as today.
  - `replica.stamp_pending_hide`, `write_chosen` (after its `nsfw` re-hide) and
    `hide_entry` (after its update): `indexing.index_entry(entity_id)`.
  - `selectors`: `visible_entry_ids(*, mode) -> QuerySet` (`pk` values of `visible`);
    `work_lines(work: Work) -> list[tuple[str, str]]` (spec order, empty skipped).
    Export both. Import-linter vault layers: `(index_hooks)` beside `(search_sources)`.
- **`apps/assistant/`**:
  - `entry_sources.py`: `EntryText(lines, review)` frozen; `Source`; `register(kind,
    source)`, `source_for(kind) -> Source | None`, `indexed_kinds() -> tuple[str, ...]`
    (registration order). Layer `(entry_sources)` beside `(chunking)`.
  - `chunking.entry_sections(entry: IndexedEntry, kind_label: str, text: EntryText) ->
    tuple[Section, ...]` (pure; spec → Which entries, which text).
  - `indexing`: extract the per-page save of `_save_page` so `index_source` and the
    hook share it (same chunk, vector-reuse and FTS rules); `index_entry_chunks(entry)`
    per spec; register it in `AssistantConfig.ready()` with `vault.index_hooks`. `_drop`
    keeps only the model delete (the trigger removes FTS rows). Log ids, kind, counts.
  - `migrations/0002`: `AFTER DELETE ON vault_entry … DELETE FROM assistant_chunk WHERE
    page_id = old.id`; `AFTER DELETE ON assistant_chunk … DELETE FROM` both FTS tables
    `WHERE rowid = old.number`.
  - `selectors`: `SearchScope(StrEnum)` (`all`, `pages`, `fiction.fiction`,
    `film.film`, `location.place`); `visible_chunks(*, mode)` per spec (entry kinds by
    `visible_entry_ids`, other sources by `visible_pages`); `search_chunks(text, *,
    mode, embedder, scope)`; `search_vault(...) -> VaultSearch(results, words_only)`
    with `SearchHit(kind, id, title, location, heading, path, excerpt)` and `anchor`
    (replaces `search_pages`, `PageHit`, `PageSearch`); `index_counts` →
    `IndexCounts(chunks, pages, entries, with_vector)`; `empty_message(scope) -> str`.
  - `adapters.words_match(query, *, public, visible, ranked)`: stale check over
    `visible`, `MATCH … rowid IN (ranked)` over the scoped set.
  - `schemas`/`api`: `AssistantSearchIn(text, scope: SearchScope = SearchScope.ALL)`;
    `AssistantHitOut(kind, id, title, location, heading, anchor, path, excerpt)`.
  - `admin`: `scope` select (spec → Search and results) in the search form of
    `reader/read.html` and the search page; entry links via `reverse`; `reindex/`
    (`assistant_chunk_reindex`, POST only, PRIVATE mode) → `vault.services
    .rebuild_search_index()`, the done message, back to the search page; button and
    help text in the right column.
- **Modules**: `fiction/chunk_sources.py`, `film/chunk_sources.py`,
  `location/chunk_sources.py` (`EntryText` from the module's own row only, `None` when
  missing); one `register` each in `ready()`.
- **Elsewhere**: `test_architecture.py`: `CROSS_CUTTING_MAY_IMPORT["assistant"] =
  {"reader", "vault"}`; `ALLOWED_NAMES` for `apps.vault.index_hooks` (`IndexedEntry`,
  `register`) and `apps.assistant.entry_sources` (`EntryText`, `register`); canary:
  the Ollama stub only for `probe is ASSISTANT_MEANING`; owner-text test covers the new
  labels.

## Tests first (one line per rule)
- sections: line order and labels per kind; empty values skipped; `Tên khác`/`Tag`
  joined by `, `; review section path `("Nhận xét",)`, absent when empty; no linked
  names (author, cast, "Chuyển thể từ"), no episode titles; long review cut at 1 500;
  missing primary name → kind label.
- hook: create, edit, add/rename/remove name, tag/untag, tag rename, tag delete each
  update the entry's chunks; unchanged save writes no row; changed review keeps the
  other chunk's vector; other kinds (note, person) get no chunks.
- privacy, every combination: kind × `nsfw` × override (none/PUBLIC/PRIVATE) × trashed
  → chunks exist iff live, stored sensitivity = `effective_sensitivity`, PUBLIC rows
  iff PUBLIC, `visible_chunks` per mode matches `vault.visible`.
- re-flag paths: `set_sensitivity` (NSFW, override), trash → no chunks, restore → chunks
  again, `write_received` with a PRIVATE version, `apply_hide`/`stamp_pending_hide`,
  `write_chosen` re-hide, `hide_entry` → PUBLIC rows gone at once.
- purge: `purge_entry`, `empty_trash`, `delete_received`, a raw `Entry` delete → no
  chunk and no FTS row of it left in either table; migration 0002 forward and back.
- search: scope `pages`/each kind keeps only its chunks; a scoped PUBLIC search takes
  no temp-table path; kept rows keep their relative order; exact primary name first;
  ≤ 20 results; entry `location` = kind label, `heading None`; hypothesis property:
  PUBLIC `search_vault` (any query, any scope, fake embedder) equals the result after
  deleting every PRIVATE entry and page; no query text in logs.
- api: new shape, `scope` default and 422 on an unknown value, PUBLIC finds PUBLIC
  entries only.
- admin: walk-throughs 1–7 (6 through `write_received`; 7 by deleting chunks then
  pressing the button); "Tìm trong" keeps its value, an unknown value searches "Tất cả"; empty scoped message; entry links
  to its change page; status line with entries; reindex POST only, PUBLIC → PIN redirect.
- canary: PRIVATE stories, films and places have chunks; probes with their names, tags
  and review text return nothing in PUBLIC mode and something in PRIVATE mode; the
  name probe's positive control passes without the stub.

## Risks
- The hook runs on every entry write and sync apply: keep it to one module query and
  the chunk compare (no Ollama call inside the transaction; vectors stay on commit).
- Nested triggers (vault_entry → assistant_chunk → FTS) fire in SQLite by default
  (inference); the purge test proves it.
- `rebuild_search_index` holds the write lock for the whole rebuild; fine for a few
  thousand entries (estimate). Report if a dev rebuild takes > 10 s.

## What the owner can use
Reader → **Tìm trong vault** finds stories, films and places too, with **Tìm trong**;
**Cập nhật chỉ mục** on the search page. Claude updates `docs/owner-guide.md` at close.

## Done when
`uv run python scripts/check.py` is green; every test above exists and passes; the
canary covers the new texts; spec and code names match; one commit
`feat(assistant): stories, films and places in the chunk index` (no push).
