# Personal Vault

Single-user, local-first personal vault (Django + django-ninja on SQLite, local RAG via
Ollama). Runs natively on Windows 11 and binds to `127.0.0.1` only.

- Requirements and decisions: [docs/PROJECT-BRIEF.md](docs/PROJECT-BRIEF.md)
- Current state and next step: [docs/PROGRESS.md](docs/PROGRESS.md)
- Guide for coding agents: [AGENTS.md](AGENTS.md) (developer commands are listed there);
  Claude Code's part: [CLAUDE.md](CLAUDE.md)

## Using it (owner)

Everything the owner does (first run on each machine, daily use, the two machines,
conflicts, backups, restore, a forgotten PIN or passphrase) is in the Vietnamese
[owner guide](docs/owner-guide.md). Real data lives in `%LOCALAPPDATA%\PersonalVault`,
outside the repo.
