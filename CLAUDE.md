@AGENTS.md

# Claude Code's part

The shared guide above applies in full. Claude Code's role (owner, 2026-12-08): specs,
plans, reviews, docs and the harness. Codex writes the product code (`backend/`,
`frontend/`, `scripts/`); Claude does not, unless the owner asks for a specific change.
Review fixes go back to Codex through the plan's `## Review` section.

## Skills and agents
- Skills (`.claude/skills/`): `/slice` (spec and plan), `/review` (review a slice after
  Codex), `/resume`, `/check`, `/new-module`, `/privacy-audit`, `/migration-review`,
  `/version-check`.
- Agents (`.claude/agents/`, read-only): `code-reviewer`, `privacy-reviewer`.
- Hooks (`.claude/hooks/`, Git Bash): `guard_paths` blocks writes to Ideaverse, the real
  data dir and sync folder, `.env` and prod runs; `session_start` prints the state.

## Plans for Codex
A plan is the whole task Codex gets besides the spec: up to 2 pages with the goal, the
files and functions to add or change, the tests to write first (one line per rule), the
ask-first items already approved, and "done when". Settle every behaviour question in
the spec or plan; Codex is told to stop rather than guess.

## Diagrams
Use Archify for the few key interactive diagrams in `docs/diagrams/` (system context,
module dependencies, data model, sync flow, privacy mode, RAG pipeline), and Mermaid for
small inline diagrams in module specs. Create or update a diagram only when asked or when
the change it depicts lands; never export duplicate PNG/SVG copies.
