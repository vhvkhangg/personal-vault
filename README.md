# Personal Vault

Single-user, local-first personal vault (Django + django-ninja on SQLite, local RAG via
Ollama). Runs natively on Windows 11 and binds to `127.0.0.1` only.

- Requirements and decisions: [docs/PROJECT-BRIEF.md](docs/PROJECT-BRIEF.md)
- Current state and next step: [docs/PROGRESS.md](docs/PROGRESS.md)
- Guide for coding agents: [AGENTS.md](AGENTS.md) (developer commands are listed there);
  Claude Code's part: [CLAUDE.md](CLAUDE.md)

## First run on a machine (owner)

Run these in PowerShell in the repo folder.

1. Install [uv](https://docs.astral.sh/uv/) and Git, then run `uv sync`.
2. Create the database and your one account (username, and a password of at least 12
   characters):
   ```powershell
   $env:DJANGO_SETTINGS_MODULE = "config.settings.prod"; uv run python backend/manage.py migrate; uv run python backend/manage.py createsuperuser
   ```
3. Start the app with `scripts\start.cmd`; the browser opens
   `http://127.0.0.1:8765/admin/`. Log in.
4. The first time, the app asks you to set a 6-digit PIN. From then on, admin opens only
   after the PIN (PRIVATE mode). Press **Khóa** in the admin header to lock at once; it
   also locks by itself after 10 minutes without use.

Real data lives in `%LOCALAPPDATA%\PersonalVault`, outside the repo.

## Forgot the PIN

Stop the app, then run (it asks you to type `RESET`):

```powershell
$env:DJANGO_SETTINGS_MODULE = "config.settings.prod"; uv run python backend/manage.py reset_pin
```

Start the app again and set a new PIN with your account password.

## Restore a backup

In PRIVATE mode, open **Máy này** and use **Sao lưu ngay** to create a fresh backup
before the rehearsal. Make sure yesterday's backup has arrived in the Drive folder.

1. Stop Personal Vault and list this machine's copies with `scripts\restore.cmd --list`.
2. Run `scripts\restore.cmd <filename>` with yesterday's filename. Check the date and
   type `yes` to confirm. Restore applies this machine's newer sync bundles before
   it finishes. If the command reports missing or unreadable bundles, wait for Drive
   and retry. Add `--anyway` to give up the reported bundles permanently. The command
   applies the readable bundles and sends the next one after the highest known number.
   Changes found only in the skipped bundles are lost on this machine. This includes
   changes that hid records after the backup. Later edits from the other machine can
   appear as conflicts.
3. Start the app with `scripts\start.cmd`, sign in, and check a known record. If the
   app opens empty, follow step 4 to put the previous database back.
4. To return to the database from before the restore, stop the app. In the app data
   folder, move the current `vault.sqlite3` and any `vault.sqlite3-wal` and
   `vault.sqlite3-shm` to another location. Rename the chosen
   `vault.sqlite3.before-restore-<timestamp>` back to `vault.sqlite3`. If the
   matching saved `-wal` or `-shm` files exist, rename those to the original names
   as well. Start the app again.

Run this rehearsal once per major phase. See the
[backup and restore design](docs/sync-backup.md#backup-and-restore) for retention and keys.
