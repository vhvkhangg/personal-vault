# A waiting NSFW mark takes effect at once

**Goal.** Close a leak in today's code (run on synthetic data, 2026-12-24): a story is on both machines, the desktop marks it NSFW and adds a picture, a credit and a new tag in a
new group; the laptop, not synced yet, edits the story. After the laptop's sync the story is a conflict, but the picture, credit, tag and group are applied and show in PUBLIC.

## The rule (approved by the owner, 2026-12-24; `docs/modules/sync.md` → An NSFW mark does not wait, `docs/privacy.md`)
1. **When a bundle brings an NSFW version of an entry that is here without the mark, and that version cannot apply (any conflict), the entry here gets the mark at once.** Nothing else of it
   changes, and the conflict stays for the owner. The filter that exists then hides the entry and all that belongs to it. "Giữ bản máy này" keeps this machine's version with the mark, as
   the page shows it; "Lấy bản máy kia" gives theirs. No new rev: a choice already made on the other machine must still apply here. Only when a bundle is applied, never on a retry, so a mark
   the owner takes off here stays off until the other machine changes the entry again.
2. **A tag used nowhere shows without the PIN only on the machine that made it** (its outbox has the change that created it), or once a normal entry uses it. A group follows its tags, as now.

Rejected: holding back everything that names the entry until the conflict is settled. Codex found eight ways it breaks (the other machine deletes the story; a restore; two stories
waiting for one tag), most from the holding itself. The rule above was tried on two machines with patches: both choices on either machine, and a purge on the desktop.

## Read
`docs/modules/sync.md` → "An NSFW mark does not wait", "One item: the rule", "Pages without the PIN", Slice 5 → "One resolution: the rule"; `docs/modules/vault.md` → the "Privacy" part on tags;
`.claude/rules/privacy.md`, `backend.md`, `testing.md`. Only the functions named here.

## Change (about 60 lines)
- `vault/replica.py`: `mark_nsfw(entity_id)`: sets the mark on an entry that has none, with no new rev, and updates the indexes as `write_received` does.
- `sync/services/apply.py`, `_apply_bundle_with`, after the loop that records the outcomes, in the same transaction, for each `vault.entry` upsert of the bundle that is not `STALE`: mark the
  entry when (a) the item's own version is marked (`nsfw` is not `False`) and its outcome is `CONFLICT` or `SKIP`, or (b) an open conflict left on the entry holds a marked version.
  (a) must also reach the items whose recording is skipped because an own conflict keeps the slot. Not in `_retry_pass`.
- `vault/selectors/tags.py`, `_visible_tags`: rule 2 in the one place that decides. Made here = a change of that tag with no `base_rev`, or a built-in one (its rev is `SEED_REV`, or a change is based on it).
- `sync/selectors.py`, `_apart_from_nsfw`: an upsert conflict on a tag that is not here is hidden.
- Stale pages: `vault/admin_kit.py` `record_token` also hashes `nsfw`; `Seen` in `sync/services/resolve.py` also carries the mark shown here (`admin.py` puts it in the form), checked with the revs.

No migration, no change of the bundle format, no new conflict kind.

## Tests first (`sync/tests/test_nsfw_sync.py`, `vault` tag and admin tests; PRIVATE as positive control)
1. The example: on the laptop PUBLIC lists no story, picture, credit, tag, group or conflict; the search and the AI's chunks do not have it; PRIVATE has all, with the laptop's own edit intact.
2. Each choice on the laptop, and each on the desktop before the laptop has seen anything: both machines end equal, no conflict left, nothing new asked.
3. The desktop purges the story while the laptop waits: nothing shows in PUBLIC on the laptop.
4. An own conflict keeps the slot (after a restore) and a marked version comes from the other machine: marked here.
5. The same rev comes with the mark while the entry here has none: marked here.
6. A marked version waits, then an earlier unmarked version of the other machine applies: still marked.
7. The mark taken off on the laptop while the conflict waits: a sync without news of that entry leaves it off.
8. A form of the story and a conflict page, both opened before the mark came: saving or choosing writes nothing, says the stale text, and the mark stays.
9. An unused tag from the other machine: hidden in PUBLIC, there in PRIVATE, also after a rename here; shown once a normal entry has it. One made here shows; a built-in one shows, renamed or not.
10. A new tag held because its name is taken here, or its group is missing: its conflict is in no PUBLIC list or page (404), and "Có xung đột trong mục NSFW…" shows.
11. Existing tests change only where these rules change them; name each in the report.

**Checks:** `uv run pytest -n auto -q backend/apps/sync backend/apps/vault`, then `uv run python scripts/check.py --fast`.
**Approved:** both rules (owner, 2026-12-24). Nothing on the ask-first list besides them: stop if something would be.
**Done when** the tests pass, the gate is green, and the audit's probe of the leak prints 0.
