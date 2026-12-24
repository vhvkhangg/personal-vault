# A waiting NSFW mark takes effect at once

**Goal.** Close a leak in today's code (run on synthetic data, 2026-12-24): a story is on both machines, the desktop marks it NSFW and adds a picture, a credit and a new tag in a
new group; the laptop, not synced yet, edits the story. After the laptop's sync the story is a conflict, but the picture, credit, tag and group are applied and show in PUBLIC.

## The rule (approved by the owner, 2026-12-24; `docs/modules/sync.md` → An NSFW mark does not wait, `docs/privacy.md`)
1. **When a bundle brings an NSFW version of an entry that is here without the mark, and that version cannot apply (any conflict), the entry here gets the mark at once.** Nothing else of it
   changes, and the conflict stays for the owner. The filter that exists then hides the entry and all that belongs to it. "Giữ bản máy này" keeps this machine's version with the mark, as
   the page shows it; "Lấy bản máy kia" gives theirs. No new rev: a choice already made on the other machine must still apply here. Only when a bundle is applied, never on a retry, so a mark
   the owner takes off here stays off until the other machine changes the entry again.
2. **A tag used nowhere shows without the PIN only on the machine that made it** (its outbox has a change of that tag), or once a normal entry uses it. A group follows its tags, as now.

Rejected: holding back everything that names the entry until the conflict is settled. Codex found eight ways it breaks (the other machine deletes the story; a restore; two stories
waiting for one tag), most from the holding itself. The rule above was tried on two machines with patches: both choices on either machine, and a purge on the desktop.

## Change (about 40 lines)
- `vault/replica.py`: `mark_nsfw(entity_id)`: sets the mark without a new rev and updates the indexes as `write_received` does.
- `sync/services/apply.py`, `_apply_bundle_with`: after `_apply_items`, before the branch that leaves an own conflict in its slot, call it for each `vault.entry` item that is a conflict, is an
  upsert and whose `nsfw` is not `False`. Not in `_retry_pass`.
- `vault/selectors/tags.py`, `_visible_tags`: rule 2 in the one place that decides.

## Tests first (`sync/tests/test_nsfw_sync.py`, `vault` tag tests; PRIVATE as positive control)
1. The example: on the laptop PUBLIC lists no story, picture, credit, tag, group or conflict; the search and the AI's chunks do not have it; PRIVATE has all, with the laptop's own edit intact.
2. Each choice on the laptop, and each on the desktop before the laptop has seen anything: both machines end equal, no conflict left, nothing new asked.
3. The desktop purges the story while the laptop waits: nothing shows in PUBLIC on the laptop.
4. After a restore, with an own conflict in the slot, a marked version from the other machine still marks the entry.
5. The mark taken off on the laptop while the conflict waits: the next sync without news leaves it off.
6. An unused tag from the other machine: hidden in PUBLIC, there in PRIVATE; shown once a normal entry has it; one made here shows.
7. Existing tests that say a waiting mark shows nothing change only where rule 1 changes them; name each in the report.

**Checks:** `uv run pytest -n auto -q backend/apps/sync backend/apps/vault`, then `uv run python scripts/check.py --fast`.
**Known limit:** after a restore of a backup from before the mark, the entry and what is added again show until the other machine's bundle is there (as any mark until the next sync).
**Done when** the tests pass, the gate is green, and P1 of the audit's probe prints 0.
