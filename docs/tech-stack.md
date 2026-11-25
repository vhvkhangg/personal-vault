# Tech stack

Pinned versions, why each was chosen, and the date it was checked against the official
source. Rule: newest stable release; skip a release younger than ~2 weeks when an older
patch exists (`CLAUDE.md` → Versions). Update through `/version-check`.

## Developer tools

| Tool | Version | Source checked | Date | Why / notes |
|:---|:---|:---|:---|:---|
| uv | 0.13.7 | PyPI, winget | 2026-11-25 | Lockfile, installs Python. 0.13.8/0.13.9 were < 2 weeks old |
| Python | 3.14.10 (uv-managed) | python.org | 2026-11-25 | Released 2026-10-25. Not 3.15: django-stubs supports up to 3.14 |
| SQLite (bundled with Python) | 3.53.1 | `sqlite3.sqlite_version` | 2026-11-25 | FTS5 `unicode61` and `trigram` tokenizers verified working |
| Git for Windows | 2.56.1 | GitHub Releases, winget | 2026-11-25 | `core.longpaths true` set globally |
| Node.js | 22.19.0 (already installed) | — | 2026-11-25 | Only for Archify now; UI phase pins the LTS |

Verified on 2026-11-25: Python 3.14 `uuid.uuid7()` returns version-7 UUIDs.
