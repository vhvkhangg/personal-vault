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

## Claude Code add-ons

| Add-on | Version | Source checked | Date | Why / notes |
|:---|:---|:---|:---|:---|
| Archify skill | v3.2.0 (MIT) | GitHub tags `tt-a1i/archify` | 2026-11-25 | Interactive diagrams. v3.3.x was < 2 weeks old. Copied from the tag's `archify/` folder into `.claude/skills/archify/` with `LICENSE` and `THIRD_PARTY_NOTICES.md`; the 15 rendered `examples/*.html` files (12 MB, not referenced) were dropped. Update check off via `ARCHIFY_UPDATE_CHECK_DISABLED=1` in `.claude/settings.json`. Needs Node ≥ 18 |
| Context7 MCP | remote, unpinned | `upstash/context7` README | 2026-11-25 | `.mcp.json`, `https://mcp.context7.com/mcp`, no API key. Sends only library names and topics |
