# Plan: Phase 2 · slice 4 · Names and dedup

Spec: [modules/vault.md → Slice 4](../modules/vault.md). Owner approved 2026-11-25
(same-kind scope by default, languages vi/zh/en/ja/ko/other, short CJK queries by
substring, top 5 similar, write API in Phase 3).

## Goal
Entries carry names; one dedup check answers "đã có" / "có thể trùng" without leaking
PRIVATE entries.

## Files
- `backend/shared/text.py` — `normalize_name()`, `has_cjk()` (pure).
- `backend/apps/vault/models.py` + migrations — `EntryName` (one primary per entry,
  unique normalized name per entry); FTS5 tables `vault_name_words` (unicode61, accents
  kept) and `vault_name_trigram` via `RunSQL` with reverse.
- `backend/apps/vault/adapters.py` — the only raw SQL: index/unindex a name, word match,
  trigram match, "name contained in query" (Adapter pattern over SQLite FTS5).
- `backend/apps/vault/services.py` — `add_name`, `remove_name`, `set_primary_name`
  (ids through the mode; entry gets `save_with_stamp`; FTS kept in the same transaction).
- `backend/apps/vault/selectors.py` — `find_duplicates(text, *, mode, kind)`,
  `list_names(entry_id, *, mode)`, primary name annotation for `EntryOut.name`.
- `backend/apps/vault/schemas.py`, `api.py` — `POST /api/dedup`,
  `GET /api/entries/{id}/names`.
- Canary — names on fixtures (through the services), probes for dedup (`{name}` body,
  differential exemption with its reason) and names.

## Tests first
- `shared/tests/test_text.py`: property tests (idempotent, case- and punctuation-
  insensitive, diacritics kept), Chinese full-width punctuation.
- `apps/vault/tests/test_names.py`: first name becomes primary, one primary, duplicate
  name refused, remove promotes another, hidden entry's names untouchable in PUBLIC.
- `apps/vault/tests/test_dedup.py`: exact/similar in vi, en, zh (2 and 4 chars), ko;
  kind scope; PUBLIC answers for hidden matches; deleted entries never returned.
- `apps/vault/tests/test_entries_api.py`: dedup and names endpoints.

## Risks
- FTS5 query syntax: user text is normalised (no punctuation) and every token quoted.
- Orphan FTS rows if a future delete path skips the service: matches are joined back
  to `EntryName`, so orphans are never returned.
