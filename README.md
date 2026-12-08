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
