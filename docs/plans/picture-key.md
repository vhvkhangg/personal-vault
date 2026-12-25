# Pictures are sealed with the sync key

**Goal.** The separate image key of each machine goes; both files of a picture are sealed with the sync key, like a bundle. **This slice removes code**: product code and tests both
end clearly smaller. If yours do not, stop and report.

**Read:** `docs/modules/media.md` → "Storage and encryption", "Pictures kept on each machine" (whole section); `docs/modules/sync.md` → "The key (S5a)"; `.claude/rules/*.md`;
`.claude/skills/migration-review/SKILL.md`.

## Change
- **`media/services/keys.py` goes**, with `keep_keys`, `keep_old_keys`, `key_path`, `own_key`, `can_open`, the memory of opened keys and the one-minute rule. Also `media.adapters.old_keys`, `_rows_by_index`, `_readable_rows`
  and what only they use in `MediaFolder` (`names`, `file_size`, `exists` when nothing else needs them); `selectors.key_is_referenced`, `selectors.key_note` (`page_notes` is then the picture line alone).
- **`pictures.py`**: `_seal_pictures` seals each file with `sync.seal_secret(content)`. **`copies.py`**: `open_checked(row, sealed, *, small)` opens with `sync.open_secret(sealed)`; `SecretCannotOpen` becomes `MediaCannotOpen`, every other
  `SyncError` surfaces as now. `folder` and `mode` go from its parameters. `keep_pictures` loses `_key_opens` and `opens`.
- **What stays as it is:** the copy here first, then Drive, whose answer is the owner's; a copy that is damaged here is replaced by a good one from Drive; `sha256` of an original; `get_media` before anything; the PIN check
  after a picture was read; `NotSetUp` first, also for a picture kept here; the room, the five minutes, the order of a run.
- **`sync`**: `machine_key_id` only answers "is sync on" now: replace it by `require_turned_on() -> None` (raises `NotSetUp`). In `hooks.py` `before_backup` and `before_install` go (only `media` used them), with `run_before_backup`,
  `run_before_install` and their protocols; in `backup.py` the call before a backup and `_add_from_old_database`. `adapters.offline_database` and `restore_connection` stay (others use them).
- **`sync/keys.py`**: the last sentence of the key file is the one in the spec: "Ảnh trong PV-Media không nén: mở khóa xong là xem được."
- **Migration `media/0004`**: remove `Media.key`, delete `MediaKey`. No data step: nothing is in use, and pictures sealed before are not read (approved below). A database or a bundle from before it follows the usual rules for an older version; change nothing there.
- With the keys gone, `mode` goes from `_seal_pictures`, `_open_picture` and `_read_picture`, and `MediaFileMissing` is caught only where a file can still be missing.
- Search `backend/` for every other use. Known: `vault/dependents.py` (`NOT_SYNCED`), `test_owner_text.py`, `test_outbox_complete.py`, `tests/test_migrations.py`, the canary's factory and probes, `media/tests/test_rules.py`, `test_media_http.py`,
  `sync/tests/test_delete_list.py`, `test_public_sync.py`, `test_keys.py` (two machines turned on at once), `test_timer.py`. In these the subject stays (a picture added twice at once, a delete of many, no number without the PIN, two machines that merge
  their keys): only the image key goes.

## Tests
- Go: `media/tests/test_keys.py` and, in `sync/tests/test_image_keys.py`, `test_storage.py` and `test_copies.py`, every test whose subject is the image key, its kept copy, its file, its memory or the old database's keys. What is left of `test_image_keys.py`
  (the page's picture line, the run after a sync, a hook that fails) moves to `media/tests/test_copies.py` or a file named for its topic.
- **Kept, adapted, not dropped:** `test_closed_meanwhile.py`; a hidden picture stays hidden whatever is kept here; pictures of the other machine open here with the folder gone; a restored backup opens its pictures
  (now: into an empty data dir with an empty ring and only the key files in the folder); an error while a picture is opened reports no key (`test_an_error_while_looking_for_a_key_reports_no_key`); a wrong sync key gives `MediaCannotOpen`, and the picture opens once the key's
  file is there; a hook that fails after a sync stops neither the sync nor the next hook; `test_no_file_and_no_log_gives_a_key_away` (one sealed file fewer).
- New, written first: (1) an upload writes two files that `sync.open_secret` opens, no `PV-Media/keys` and no other file; (2) a picture sealed with an older key of the ring opens after a newer key was added, and one whose key is only in a key file opens too;
  (3) while this machine has no identity file in the folder, an upload whose keys do not open the other machine's is refused with the sync error, and writes neither a file nor a row; (4) opening a picture kept here with a key of the ring reads nothing from the sync folder.
- `test_timer.py`: the order sync → backup → pictures is still shown, also after a failed sync or backup, by watching `backup_if_due` instead of the removed hook.
- `test_migrations.py`: `test_dropping_the_picture_mark_keeps_every_picture_both_ways` goes between 0002 and 0003 with historical models (0004 cannot be undone while there are pictures: the column has no default; that is accepted). One new test: 0004 keeps every
  picture row with its other columns.
- `sync/tests/test_rehearsal.py` stays green unchanged, apart from a column it names.

**Checks:** pytest `-n auto -q` on `backend/apps/media backend/apps/sync backend/shared backend/tests/test_architecture.py backend/tests/test_owner_text.py backend/tests/test_outbox_complete.py backend/tests/test_migrations.py`, the canary with `-k "media or sync or baseline"`, then the static steps of `scripts/check.py`.
**Approved** (owner, 2026-12-25): the picture format, the migration that drops the column and the table, no support for pictures sealed before.
**Done when** the tests pass, `git grep -n "MediaKey\|key_path\|image key"` finds nothing under `backend/` outside migrations, and the diff removes far more than it adds.
