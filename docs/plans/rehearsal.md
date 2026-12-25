# Rehearse two machines (A8)

**Goal.** One test that plays ordinary days of one owner with two machines: two data folders, two key stores, one sync folder, and **every step in a process of
its own**, with the real sealing, files and database. Tests only: no product code changes. A step that fails because the product is wrong is a finding: stop and
report it with the exact step; do not change the product, and do not weaken the test.

**Why.** Today's two-machine tests swap two databases inside one process (`test_delete_list.py`), so they share the data dir, the key store and everything kept in memory.

**Read:** `docs/modules/sync.md` → "The key (S5a)", "An NSFW mark does not wait"; `.claude/rules/testing.md`, `privacy.md`; `backend/apps/sync/tests/test_restore_process.py` (the
class `Computer` and its child settings), `test_round_trip.py` (`_snapshot`), `tests/laptop.py` (`populate`).

## Files
- **`backend/apps/sync/tests/computers.py`** (new): `Computer`, `CHILD_SETTINGS` and `CHILD_APP_SETTINGS` move here from `test_restore_process.py`, which imports them; its tests keep their
  assertions. A computer gets its own data dir, settings dir and key store. The key store of a child is a small `keyring` backend written into the settings dir (as the child settings are) that keeps
  one text per service and entry in a file beside it; the restore tests go on with the null one. `run` takes the name of the command.
- **`backend/apps/sync/tests/rehearsal_steps.py`** (new): what the owner does, one plain function for each step, run in the child by `python -m apps.sync.tests.rehearsal_steps <step> [json]` after
  `django.setup()`; it prints one JSON answer. Steps go through the modules' services and selectors, and what is **shown** is read through the admin pages with Django's test `Client`, without
  and with the PIN. No step reads or writes the other machine's folders.
- **`backend/apps/sync/tests/test_rehearsal.py`** (new): the days below. Every child gets a folder by name before it could look for a real Google Drive, and no real Ollama (as `CHILD_SETTINGS` does).

## The days (one test; the state goes on from day to day)
1. **First machine.** Desktop: migrate, `sync_setup --name desktop --folder …`, `populate()` and one story with a rating and a picture; `sync_now`. One key file in the folder, one key in its store.
2. **Second machine.** Laptop: migrate, `sync_setup --name laptop` with the same folder; it takes the same key and makes no second file; `sync_now`. **Same data** (below), and the picture opens.
3. **Each edits something else**, both sync, twice in turn: same data, no conflict.
4. **Both edit one story, offline.** Desktop marks it NSFW (with the PIN) and adds a picture; laptop changes its rating. Desktop syncs, then laptop. On the laptop without the PIN: the story, its new
   picture and its old one are in no page (list, detail, picture list, sync page) and the picture's address gives 404; with the PIN the conflict is there. The laptop takes the other version; both sync: same data, NSFW on both.
5. **Drive is late.** Desktop syncs twice (an edit, then an edit of the same story). The first file is moved away before the laptop syncs: nothing is applied and the sync page names the bundle it waits for. The file comes back;
   the laptop syncs: same data, no problem left.
6. **Deleted for good.** Laptop moves a story with a picture to the trash and empties it; both sync: gone on both, same data.
7. **The desktop's disk dies.** Desktop: `backup_now`; then one more edit and `sync_now`. Its data dir **and its key store** are emptied (a new folder, a new store). `restore_backup --list` and
   `restore_backup <name> --yes --folder …`, start the app once (`app_running`), `sync_now`: the edit made after the backup is back, the picture opens, and after the laptop syncs: same data.
8. **After it.** Desktop makes a new story, both sync: same data. No machine has an open conflict or a problem, and no page without the PIN names the NSFW story.

**Same data** is one step, `snapshot`: every synced row of every synced model as `test_round_trip._snapshot` reads it (move that function to `laptop.py`, both use it), compared between the machines.
A column that may differ by design is left out by name with its reason; if one differs that the spec does not explain, that is a finding.

## Rules for the test
- Synthetic data only; names carry `CANARY-PRIVATE` where they must not show. A failing child shows its error, not its answer.
- No fixed waits. A child takes about 2–3 s, so ask several things in one step where they belong to one moment; the whole test stays under 2 minutes.
- Times: the children use the real clock. Where order matters (`backup`, bundles) the steps' own order gives it.

**Checks:** pytest on `test_rehearsal.py`, `test_restore_process.py`, `test_round_trip.py`, then `scripts/check.py --fast`.
**Approved:** `docs/plans/simplify.md`, question 5 (owner, 2026-12-24). No new dependency, no migration.
**Done when** the days pass twice in a row, the restore tests still pass, and the report names every finding about the product.
