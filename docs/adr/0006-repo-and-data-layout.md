# ADR-0006: Repo layout with backend/ and frontend/, data outside the repo

Date: 2026-11-24 · Status: accepted

## Context
The project has a Python backend now and a React frontend later. Real data (database,
media, keys) must never be committed or synced as an open file.

## Decision
The repo has `backend/` (Django), `frontend/` (UI phase), `scripts/` and `docs/`, as in
the brief §10.1. App data lives in `%LOCALAPPDATA%\PersonalVault`; shared files (sync
bundles, backups, media) live in the Google Drive for desktop folder. Neither is inside
the repo. The Ideaverse vault is read from `IDEAVERSE_PATH` and never written.

## Consequences
- Tests use temporary directories; no real data can reach git.
- Changing the top-level layout needs the owner.
