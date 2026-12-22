---
paths:
  - "docs/**"
  - "CLAUDE.md"
  - "AGENTS.md"
  - "README.md"
---

# Documentation rules

- English, plain and short. Vietnamese only for domain terms, with the English term from
  `docs/glossary.md`. One exception: `docs/owner-guide.md` is written for the owner in
  Vietnamese (owner, 2026-12-13) and is updated in the slice that changes how the owner
  uses the app. A second one: `docs/tong-quan.html`, one page in Vietnamese with what every
  module does, its limits and what is missing (owner, 2026-12-22), updated in the slice that
  changes any of them. Backup, sync and restore get no guide text: their screens explain
  themselves (owner, 2026-12-21).
- One fact in one place. Link to the source instead of copying (for example, link to
  `docs/tech-stack.md` instead of repeating versions).
- Project state lives only in `docs/PROGRESS.md`; history lives in git. No status
  banners, handoff notes, review-round counters, "FROZEN" or "DONE" labels in other docs.
- Keep `docs/` at about 30 files or fewer. Before adding a file, check whether an
  existing one should hold the content.
- ADRs (`docs/adr/NNNN-title.md`) only for decisions that are hard to reverse; one page
  max: Context, Decision, Consequences. A superseded ADR gets one line pointing to the
  new one; do not edit its decision.
- Plans (`docs/plans/`) are ≤ 2 pages, written for the implementer (`CLAUDE.md` → Plans
  for the implementer).
  A plan is deleted when its slice closes (git keeps it); decisions belong in the spec.
- Module specs (`docs/modules/<module>.md`) follow `docs/adding-a-module.md`.
- Diagrams: small inline Mermaid only, where it says more than text. Update one only when the
  change it shows lands. No separate diagram files (owner, 2026-12-21).
- Label claims that are not checked: verified / inference / assumption / estimate.
- Never put real owner data (names, accounts, titles, amounts) in docs.
