# Privacy design

Requirements and the threat model: [PROJECT-BRIEF.md §4](PROJECT-BRIEF.md). Coding rules:
[.claude/rules/privacy.md](../.claude/rules/privacy.md). This file explains how the
requirements are implemented. Changing it needs the owner's approval.

## Threat model in one line

PRIVATE means "someone looking at the screen must not see it". Both machines hold all
data; privacy is a **display mode**, not encryption at rest.

## Effective sensitivity of a record

Resolved in one function in `vault` (planned for Phase 2), in this order:

1. `nsfw` is set → PRIVATE.
2. The record has a sensitivity override → that value.
3. The module's default (brief §6.1) → that value.
4. Nothing applies → PRIVATE (fail-closed).

A child record (ledger line, decision history row) has its owner entry's sensitivity.
Media follows its owner record; unattached media is PRIVATE.

## Privacy mode of a request

```mermaid
stateDiagram-v2
  [*] --> PUBLIC: app opens / login
  PUBLIC --> PRIVATE: correct 6-digit PIN
  PRIVATE --> PUBLIC: lock shortcut
  PRIVATE --> PUBLIC: 10 min without activity
  PRIVATE --> PUBLIC: logout / session lost
```

- Stored in the Django session as a flag plus the time of last activity. No login
  profiles, no session epochs (lesson from the old repo's ADR-0029).
- A small helper turns the request into `PrivacyMode.PUBLIC | PrivacyMode.PRIVATE`.
  Missing, malformed or expired values give PUBLIC.
- The PIN is hashed with Argon2, separate from the login password, with an attempt limit.

## Where filtering happens

Only in selectors. Each app's `selectors.py` starts every query from the shared
visibility filter in `vault`, which takes the mode explicitly:

- PUBLIC → only entries whose effective sensitivity is PUBLIC, not in trash.
- PRIVATE → all entries not in trash.

Consequences that follow from "only selectors" and need no extra code elsewhere: counts,
dashboards, exports and search results are computed from filtered querysets; a PRIVATE
detail is simply "not found" (404).

Special cases handled in their own selector:

- **Links** from a PUBLIC entry to a PRIVATE one are dropped, with no count or marker.
- **Dedup** in PUBLIC mode that matches a PRIVATE name returns only "already exists in a
  private entry".
- **RAG** stores the effective sensitivity on every chunk; PUBLIC mode retrieves only
  PUBLIC chunks. A sensitivity change re-flags the chunks.
- **URLs** carry UUIDs only, so browser history never shows a title.
- **Logs** carry IDs only.

## How it is tested

- **Canary scan** (`backend/tests/`): every PRIVATE test record contains `CANARY-PRIVATE`.
  In PUBLIC mode the test calls every registered API endpoint (list, detail, search,
  dedup, export…) and asserts no response body contains the canary. New endpoints are
  picked up automatically from the URL resolver.
- **Property tests** (hypothesis) for the sensitivity resolution and the visibility
  filter.
- **Review**: `/privacy-audit` and the `privacy-reviewer` agent on any diff that touches
  selectors, API, search, export, sync or RAG.
