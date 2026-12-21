# Tech stack

Pinned versions, why each was chosen, and the date it was checked against the official
source. Rule: newest stable release; skip a release younger than 1 week when an older
patch exists (`AGENTS.md` → Versions; it was 2 weeks until 2026-12-21, as the notes below say). Update through `/version-check`.

## Developer tools

| Tool | Version | Source checked | Date | Why / notes |
|:---|:---|:---|:---|:---|
| uv | 0.13.7 | PyPI, winget | 2026-11-25 | Lockfile, installs Python. 0.13.8/0.13.9 were < 2 weeks old |
| Python | 3.14.10 (uv-managed) | python.org | 2026-11-25 | Released 2026-10-25. Not 3.15: django-stubs supports up to 3.14 |
| SQLite (bundled with Python) | 3.53.1 | `sqlite3.sqlite_version` | 2026-11-25 | FTS5 `unicode61` and `trigram` tokenizers verified working |
| Git for Windows | 2.56.1 | GitHub Releases, winget | 2026-11-25 | `core.longpaths true` set globally |
| Node.js | 22.19.0 (already installed) | — | 2026-11-25 | Only for Archify now; UI phase pins the LTS |
| Babel (one-off, not a dependency) | 2.18.0 | PyPI | 2026-11-26 | CLDR names (vi, en), currency symbols and decimals for `scripts/gen_reference_data.py`, run with `uv run --with babel==2.18.0`. Owner approved 2026-11-26. 2.19.0 was < 2 weeks old |
| Ollama (owner tool) | 0.40.20 | GitHub Releases, winget | 2026-12-16 | Local embeddings (later answers) over `http://127.0.0.1:11434`, `docs/modules/assistant.md`. Installed on the laptop with `winget install --id Ollama.Ollama --version 0.40.20 --exact` (owner asked, 2026-12-16); 0.40.21 and 0.40.22 were < 2 weeks old. It updates itself; any newer stable is fine, never older: the app names models with the `:local` suffix (`assistant.md` → Slice 7 → Visibility). Models (chosen by measurement, `assistant.md` → Slice 7 → Results, 2026-12-18): `bge-m3` (1.2 GB) for search by meaning and `qwen3.5:4b` (3.3 GB) for answers on the laptop, by `ollama pull`, and `qwen3.5:9b` (6.6 GB) for answers on the desktop (measured 2026-12-21). Same Ollama version on the desktop. Avoid the `qwen3:4b` tag: it is now thinking-only. Called with the standard library, no Python client |
| xlrd (one-off, not a dependency) | 2.0.2 | PyPI | 2026-12-14 | Reads the statistics office's `.xls` exports for `scripts/gen_admin_units.py`, run with `uv run --no-project --with xlrd==2.0.2`; latest stable (2025-06-14), pure Python, checked on Python 3.14. Owner approved 2026-12-14 |

Verified on 2026-11-25: Python 3.14 `uuid.uuid7()` returns version-7 UUIDs.

## Python dependencies (pinned in `pyproject.toml`, locked in `uv.lock`)

Checked on PyPI 2026-11-25. All support Python 3.14.

| Package | Version | Why / notes |
|:---|:---|:---|
| django | 6.1.4 | Auth (Argon2), sessions, CSRF, migrations, admin. Supports Python 3.12–3.15. [Security patch](https://www.djangoproject.com/weblog/2026/dec/02/security-releases/) checked on PyPI 2026-12-13 |
| django-ninja | 1.8.0 | API with automatic OpenAPI |
| argon2-cffi | 25.1.0 | Argon2 password hashing |
| waitress | 3.0.2 | WSGI server for Windows, bound to 127.0.0.1 |
| whitenoise | 6.12.0 | Serves static files (`WHITENOISE_USE_FINDERS`, no collectstatic) |
| pyrage | 1.4.0 | age passphrase encryption (scrypt) for sync bundles, backups, PRIVATE media (brief §4.4). MIT; Rust `abi3` wheel for win_amd64, runs on 3.14 (tested 2026-12-01). Released 2026-08-23. Owner approved 2026-12-01 |
| pillow | 13.0.0 | Media (`docs/modules/media.md`): checks that an upload is a JPEG, PNG, WebP or GIF picture, reads its size, makes the small WebP picture. MIT-CMU; `cp314` win_amd64 wheel. Released 2026-10-16, checked on PyPI 2026-12-14. Owner approved 2026-12-14 |
| keyring | 25.7.0 | The passphrase in Windows Credential Manager (brief §4.4). MIT; pulls pywin32-ctypes 0.2.3, jaraco.classes 3.4.0, jaraco.functools 4.6.0, jaraco.context 6.1.2, more-itertools 11.2.1 (checked 2026-11-30). Owner approved 2026-12-01 |
| feedparser | 6.0.14 | Feed (`docs/modules/feed.md`): parses RSS/Atom into entries, handles encodings and date formats, sanitises embedded HTML. BSD-2-Clause, pure Python wheel, Python ≥3.10 with a 3.14 classifier. Released 2026-07-30, checked on PyPI 2026-12-15. Owner approved 2026-12-15 |
| feedparser-sgmllib | 2.1.0 | Required by feedparser 6.0.14 (`>=2,<3`). PSF-2.0, pure Python wheel, 3.14 classifier. Released 2026-08-02, checked on PyPI 2026-12-15 |
| PyYAML | 6.0.4 | Import (`docs/modules/portability.md` → Import from markdown files): reads frontmatter as a node tree (`yaml.compose` with `SafeLoader`); Phase 8's Reader needs it too. MIT, Windows wheels for 3.14, Python ≥3.10 with 3.14 and 3.15 classifiers. Released 2026-11-20; 6.0.5 (2026-12-15) was < 2 weeks old and lists no security fix. Checked on PyPI 2026-12-15. Owner approved 2026-12-15. Its stubs (`types-pyyaml`) already come with django-stubs |
| markdown-it-py | 4.3.0 | Reader and RAG's shared parser (`docs/modules/reader.md` → Slice 1): CommonMark tokens with line maps, plugins for our Obsidian syntax. MIT, pure Python wheel, Python ≥3.10 with a 3.14 classifier, ships type hints. Released 2026-11-10, checked on PyPI 2026-12-15. Owner approved 2026-12-15 |
| mdit-py-plugins | 0.7.0 | `front_matter` and `dollarmath` for the shared parser (it has no wikilink or comment plugin: ours). MIT, pure Python wheel, 3.14 classifier, needs markdown-it-py <5. Released 2026-11-10, checked on PyPI 2026-12-15. Owner approved 2026-12-15 |
| nh3 | 0.3.8 | Allow-list HTML sanitiser for the Reader's rendered pages (Phase 8 slice 2). MIT, `abi3` Windows wheels. Released 2026-11-17, checked on PyPI 2026-12-16. Owner approved 2026-12-15 |
| ruff (dev) | 0.17.7 | Format + lint incl. `S` and `T20`. PyPI 2026-12-21; 0.17.8 was < 1 week old |
| mypy (dev) | 2.4.1 | Strict type checking |
| django-stubs (dev) | 6.1.2 | Django types for mypy. 6.1.3 (2026-12-06) reports 3 new type errors in our selectors: upgrade together with their fix |
| import-linter (dev) | 2.17 | Layer contracts. PyPI 2026-12-21; 2.18 was < 1 week old |
| pip-audit (dev) | 2.10.1 | Audits `uv export` requirements with hashes |
| pytest (dev) | 9.2.0 | Test runner |
| pytest-django (dev) | 4.14.0 | Django integration |
| pytest-cov (dev) | 7.1.0 | Branch coverage |
| pytest-xdist (dev) | 3.9.0 | Parallel tests in the gate (`-n auto`), with `execnet` 2.1.2. MIT. Released 2026-12-12, checked on PyPI 2026-12-21. Owner approved 2026-12-01 |
| hypothesis (dev) | 6.171.0 | Property tests. PyPI 2026-12-21; newer ones were < 1 week old |

## CI

| Item | Version | Notes |
|:---|:---|:---|
| GitHub runner | `windows-latest` | Same OS as both machines |
| actions/checkout | v7.0.1 (pinned SHA) | Released 2026-07-20 |
| astral-sh/setup-uv | v10.3.3 (pinned SHA) | v10.4.0 was < 2 weeks old |

## Claude Code add-ons

| Add-on | Version | Source checked | Date | Why / notes |
|:---|:---|:---|:---|:---|
| Archify skill | v3.2.0 (MIT) | GitHub tags `tt-a1i/archify` | 2026-11-25 | Interactive diagrams. v3.3.x was < 2 weeks old. Copied from the tag's `archify/` folder into `.claude/skills/archify/` with `LICENSE` and `THIRD_PARTY_NOTICES.md`; the 15 rendered `examples/*.html` files (12 MB, not referenced) were dropped. Update check off via `ARCHIFY_UPDATE_CHECK_DISABLED=1` in `.claude/settings.json`. Needs Node ≥ 18 |
| fast-uri (Archify, transitive via ajv) | 3.1.9 | GitHub advisory, npm | 2026-11-26 | Fixes 5 Dependabot alerts on 3.1.7 (owner approved 2026-11-26). Lockfile only: `npm update fast-uri --package-lock-only` |
| Antigravity CLI (owner tool) | 1.6.1 | installed, `antigravity.google/docs` | 2026-12-21 | The implementer, run by `scripts/implement.py`. Its Windows sandbox needs Windows 11 24H2 or later. It updates itself; the script checks the barriers again after each update |
| Serena MCP | 2.1.0 | PyPI `serena-agent` | 2026-12-21 | `.mcp.json` starts `serena`; on each machine: `uv tool install -p 3.13 serena-agent==2.1.0` (the README's command). Latest stable, released 2026-10-19 |
| Context7 MCP | remote, unpinned | `upstash/context7` README | 2026-11-25 | `.mcp.json`, `https://mcp.context7.com/mcp`, no API key. Sends only library names and topics |
