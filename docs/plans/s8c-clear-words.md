# S8c — Nothing left to guess around a restore

Goal: the restore page says why it is open and what leaving means, a badly damaged database leads back to it instead of an endless
wait, and the sync and backup buttons answer. Spec, the only part to read: `docs/modules/sync.md` → "Nothing left to guess (S8c, owner
2026-12-24)"; every text is there, word for word. No migration, no dependency, no change to the sync format or to what a restore does.
Approved by the owner 2026-12-24.

## Code (all under `backend/`)
1. **Reasons.** `apps/sync/views.py`: `_to_choose` already has `found`; in place of `_LEAVE_LABELS` keep one small frozen dataclass per
   `LiveDatabase` state (leave label, reason, explanation) and pass its texts to `restore_page.html`. The reason stands under the
   notices, the explanation above the leave button.
2. **Damaged at the start.** `config/startup.py`: new `migrate_data()`, called by `config/wsgi.py` in place of
   `call_command("migrate")`. It catches `Exception` from migrating, closes the connection, asks `services.look_at_database()`;
   `DAMAGED` → log the error's type, the line on stderr and `sys.exit(services.ExitCode.OPEN_RESTORE)`; anything else → `raise`. The launcher already
   follows code 10 from the app.
3. **Waiting page.** `views.py`: new `app_address`, safe methods only, never cached: 404 while the job is `LEAVING`, else a redirect to
   `services.RESTORE_ADDRESS`. `config/restore_urls.py`: `path("admin/login/", views.app_address)`. `templates/sync/waiting.html`: on
   `answer.status >= 500` show the text (a hidden `role="alert"` paragraph) and stop asking. Its comment and the one in
   `services/leave.py` say that only the server that opens next answers with 200: make them true again.
4. **Second start.** One constant for the sentence, used by `config/startup.py` and `management/commands/start_check.py`.
5. **Changes left behind.** `apps/vault/adapters.py`: `old_unsent_revs(db: sqlite3.Connection)` gives the revs of `vault_syncchange` rows
   with `sent_at IS NULL` and no row of the same entity, entity_id and rev whose `bundle` is not null, and whether it could read to the
   end (no such table: none, read to the end). Pattern: `apps/media/adapters.py` → `old_keys`, `_readable_rows`. It is a read, so
   `sync` gets it through vault's `selectors`, not `services` (`test_outbox_complete.py` lists every service). Which revs the copy
   lacks: the existing `list_changes(mode=PrivacyMode.PRIVATE)` with `rev__in`, in chunks of 500.
   `apps/sync/services/backup.py`: enum `LeftBehind` (`NONE`, `SOME`, `UNKNOWN`), field `left_behind` on `RestoreChoice`, worked out in
   `_restore` after `_refuse_incomplete` with `adapters.offline_database()` and `adapters.restore_connection(candidate)`, as
   `_add_from_old_database` does. `SOME` too when the old database is not the backup's machine (`is_same_machine` is false, also when its
   machine row is damaged) and `sync_outgoingbundle` holds or may hold a row (`adapters._waiting_numbers`, `_outgoing_row`); for the
   same machine the restore already delivers that bundle or says `is_waiting_lost`. An `OSError` or `sqlite3.Error` → `UNKNOWN`,
   logged by type only. `test_restore_job.py` and `test_restore_command.py` build a `RestoreChoice`: add the field. The note stands in `restore_notes`
   right after the one for `sets_aside`.
6. **Buttons.** `apps/sync/admin.py`: `sync_now_view` and `backup_now_view` add Django messages; none when there is no
   `Machine` yet (`machine_status().name is None`), but `NotSetUp` with a machine (its keys are lost) shows its text. Build the sync text
   in one small function from `SyncResult` and a fresh `selectors.machine_status` (`has_unsent`, `problems`, `backup_problem`).

## Tests first (extend the named files in `apps/sync/tests/`)
- `test_restore_page.py`: reason and explanation for no database and for a damaged one; neither for a whole one; still there after a
  failed try; `/admin/login/` leads to the page and is 404 while leaving; the two address tests know it.
- `test_restore_process.py`: `start_app` on a file of garbage, and on a database whose first pages are overwritten: return code 10, the
  line on stderr, no "Traceback", the file's bytes unchanged. A migration that fails on a whole database ends with its error, not 10.
- `test_leave.py`: the waiting page holds the text for 500, hidden.
- `test_start_check.py`: the sentence of a second start (`RUNNING` there changes); the restore command keeps its own.
- `test_restore.py`: an unsent change made after the backup → `SOME`; made before it → `NONE`; everything sent → `NONE`; a second sending
  of a rev that a bundle carried → `NONE`, of one marked sent with no bundle → `SOME`; a waiting bundle in an old database whose machine row is
  damaged, and in one of another machine → `SOME`; no old database → `NONE`; `vault_syncchange` damaged → `UNKNOWN`; the old file cannot be opened → `UNKNOWN`, and
  the restore still works; another machine's backup over this one → `SOME`. `test_restore_command.py`: both notes and their place.
- `test_sync_now.py`: each text of the spec as success, warning or error; the same text in both modes with an NSFW story waiting; none
  before set-up; a machine without keys and `SyncBusy` show their message; a backup problem makes it a warning. `test_backup.py`: the success text; a failure shows no success.

Focused checks: `uv run pytest` on those files, `uv run python scripts/check.py --fast`.

## Done when
Every text of the spec appears where it says, each line above has a test, and the gate passes.
