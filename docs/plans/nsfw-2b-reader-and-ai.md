# N2b — Reader and AI without a level

**Goal.** The AI index holds no NSFW entry, so nothing in Reader or the assistant needs a level or a mode. Runs after N2a.

**Read first.** `docs/privacy.md`; `docs/modules/assistant.md` and `docs/modules/reader.md` (where they speak of a sensitivity, a mode, or two word tables,
`docs/privacy.md` and this plan win).

## Reader
- `sources.Source.sensitivity` and `sensitivity_of` go. `visible_pages(mode=…)` → `all_pages()`: every page, also of a source no longer configured (it keeps
  showing until the scan that drops it, as with the PIN today). Every selector, API route and admin view loses `mode`.

## Assistant
- An NSFW entry gets no chunk: the entry index step treats `nsfw` like an entry in the trash. Marking one (here or by a received bundle) deletes its chunks in the same
  transaction as the change; clearing the mark queues it for indexing like a new entry. Its answers already made: `_readable` finds the cited entry gone and the answer is "not found", as for a deleted one.
- `visible_chunks()` = chunks of live, not NSFW entries (`visible_entry_ids(mode=PUBLIC)`) and of existing pages. This second check stays: it keeps the rule true
  between a change and its index step. No `mode` in selectors, retrieval, lookups, answers, API or evaluation; `AnswerJob.mode` goes, with "keep N per mode" → keep N.
- `Chunk.sensitivity` goes. One word table: `assistant_words_all` stays and `assistant_words_public` goes. BM25 then counts only chunks that may show; the check for stale rows
  (`_STALE_PUBLIC`) runs on the one table, so a row outside `visible_chunks()` never changes an answer's order.
- Tag search uses the tags of a normal page.
- `shared.privacy.Sensitivity` goes (nothing uses it any more).
- Architecture test: the exemption list for selectors without `mode` gets Reader's and the assistant's, one reason each.

## Left over from N2a
Comments that still say "PRIVATE" about a record say "NSFW": `sync/services/apply.py:10`, `sync/services/resolve.py:10`, `sync/services/transfer.py:5`, `vault/selectors/outbox.py:2`.

## Migration (reversible; ask-first item approved 2026-12-22)
assistant: delete chunks of NSFW entries, drop the column, replace the delete trigger, drop `assistant_words_public`. Back: the column (all PUBLIC), the table refilled from the chunks, the old
trigger. The chunk table is derived data: nothing the owner typed is touched.

## Tests first
1. Marking an entry NSFW: its chunks, words and vectors are gone at once, by the service and by a received bundle; an answer that cites it is not found; clearing brings the chunks back at the next index step.
2. An NSFW entry never reaches the model: the echoing fake shows no word of it, for each scope, for a tag question, with the PIN entered too.
3. With a leftover chunk of an NSFW entry planted by hand: not found, not counted, same order of results as without it.
4. Reader and assistant answers are the same with and without the PIN. A page of a source no longer configured shows until the scan.
5. Migration forward and back with chunks of normal and NSFW entries; the trigger deletes words with their chunk both ways.
6. Canary: RAG probes expect no canary in both modes; their positive control is a normal entry's own marker, so the probe is known to return data.

Run the focused tests of `reader` and `assistant`, then lint, format, types, imports; `--fast` once at the end.

**Done when** the tests pass and `grep -rni "sensitivity" backend --include=*.py` finds only migrations.
