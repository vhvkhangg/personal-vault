# Personal Vault

Single-user, local-first personal vault (Django + django-ninja on SQLite, local RAG via
Ollama). Runs natively on Windows 11 and binds to `127.0.0.1` only.

- Requirements and decisions: [docs/PROJECT-BRIEF.md](docs/PROJECT-BRIEF.md)
- Current state and next step: [docs/PROGRESS.md](docs/PROGRESS.md)
- Guide for Claude Code: [CLAUDE.md](CLAUDE.md) (developer commands are listed there)

## First run on a machine (owner)

1. Install [uv](https://docs.astral.sh/uv/) and Git, then in the repo folder run
   `uv sync`.
2. Create your login for the real data (asks for a username and password):
   ```powershell
   $env:DJANGO_SETTINGS_MODULE = "config.settings.prod"; uv run python backend/manage.py createsuperuser
   ```
3. Start the app with `scripts\start.cmd`; the browser opens
   `http://127.0.0.1:8765/admin/`.

Real data lives in `%LOCALAPPDATA%\PersonalVault`, outside the repo.
