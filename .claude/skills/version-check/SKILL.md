---
name: version-check
description: Check and pin a tool or dependency version from the official source. Use before adding or upgrading any dependency or tool, and when pip-audit reports a vulnerable version.
argument-hint: "[package or tool]"
---

For **$ARGUMENTS**:

1. Adding a new dependency or tool, or a major upgrade, needs the owner's approval first
   (`CLAUDE.md` hard rule 6). Ask in one batched message with a default.
2. Look the version up at the official source, never from memory:
   - Python packages: `https://pypi.org/pypi/<name>/json` (`info.version`, `releases`
     upload times).
   - npm packages: `https://registry.npmjs.org/<name>` (`dist-tags.latest`, `time`).
   - Tools: the vendor's release page or GitHub Releases API.
3. Pick the newest **stable** release (no alpha/beta/rc). If it is younger than ~2 weeks
   and an older patch of the same line exists, pick that older patch. A security fix
   overrides the 2-week rule.
4. Check compatibility: Python 3.14 support (classifiers or `requires_python`), Django
   6.1 support for Django packages, and the package's maintenance (last release date).
5. Pin exactly in `pyproject.toml` (`==`), run `uv lock`, then `/check`.
6. Record in `docs/tech-stack.md`: package, version, why, date checked.
