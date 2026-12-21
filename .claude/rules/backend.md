---
paths:
  - "backend/**"
  - "scripts/**"
---

# Backend rules (Django + django-ninja)

Layering and principles: `coding-principles.md`. Privacy: `privacy.md`.

## App layout
Each app under `backend/apps/<app>/` has only the files it needs from:
`models.py · services.py · selectors.py · adapters.py · api.py · schemas.py · admin.py
· migrations/ · tests/`. Split a file into a package only when it passes ~400 lines.

## Models
- Primary keys: `UUIDField(primary_key=True, default=shared.ids.new_id, editable=False)`
  (UUIDv7). Never auto-increment ids.
- Main records inherit `vault.Entry` (multi-table inheritance). Child records are plain
  models with a `ForeignKey` to their owning entry. No `GenericForeignKey`.
- Choices are `models.TextChoices`. Constraints (`UniqueConstraint`, `CheckConstraint`)
  live in the model `Meta`, so the database enforces them too.
- Timestamps are timezone-aware UTC (`USE_TZ = True`); get "now" from the clock adapter
  in services so tests can freeze it.
- Text from users is stored NFC-normalised (`unicodedata.normalize("NFC", …)`; names
  are compared through `shared.text.normalize_name`).

## Owner-facing text (owner, 2026-12-13; finance.md → Slice 1b)
- Labels on the models (`verbose_name`, `help_text` with an example, choice labels,
  `Meta` and `AppConfig` names), in Vietnamese; familiar English words stay (tag, link,
  handle, ID, follow, PIN, NSFW, passphrase). Every `public_message`, constraint
  `violation_error_message` and command `help`/output is a Vietnamese sentence, fixed per
  rule, one constant when a constraint and a service share the rule.
  `backend/tests/test_owner_text.py` enforces it; Django's missing texts go in
  `backend/locale/vi/` (`uv run python scripts/compile_messages.py`).

## Services (writes)
- One function per use case, keyword-only arguments, full type hints, returns the model.
- Wrap multi-row writes in `transaction.atomic()`.
- Validate business rules here and raise domain exceptions; never trust the caller.
- Every write to a synced record records a sync outbox row in the same transaction, through the vault
  helpers (`create_entry`, `save_with_stamp`, `insert_record`, `save_record`,
  `delete_record`); `backend/tests/test_outbox_complete.py` checks it.
  Data that stays on one machine (search index, fetched articles, sync and set-up state)
  records none; its spec says so and that test lists it with the reason.

## Selectors (reads)
- Take `mode: PrivacyMode` explicitly and start from the shared visibility filter.
- Return querysets or plain data; use `select_related` / `prefetch_related` to avoid
  N+1 queries.

## API (django-ninja)
- Handlers are thin: parse schema → call one service or selector → return schema.
- Map domain exceptions to HTTP errors in one place (`config/api.py` exception handlers).
- Paths use UUIDs only. List endpoints are paginated; a record's own short lists (its
  relationships, accounts, follow history) may answer whole.
- Every endpoint gets a Django test-client test and is picked up by the canary test.

## Security (adapted from ECC `django-security`)
- Bind to `127.0.0.1` only. `DEBUG = False` outside `dev`. `ALLOWED_HOSTS` is
  `["127.0.0.1", "localhost"]`.
- Session cookie `HttpOnly`, `SameSite=Lax`; CSRF on for every unsafe method, including
  the ninja API (session auth).
- Passwords and PIN hashed with Argon2; rate-limit failed logins and PIN attempts.
- Never build SQL with f-strings; use the ORM or parameterised `cursor.execute(sql, params)`.
  Raw SQL is allowed only for FTS5 and lives in the app's `selectors.py` or an adapter.
- Markdown or HTML from users, RSS or imports is sanitised with `nh3` (allow-list) before
  rendering. No `mark_safe` on user content.
- Secrets come from `.env` / keyring, never from code. Paths come from settings and use
  `pathlib`.
- No `eval`, `exec`, `pickle` on untrusted data, `subprocess` with `shell=True`, or
  `yaml.load` without `SafeLoader`.

## Windows specifics
- `pathlib.Path` everywhere; open files with `encoding="utf-8"`.
- Keep new paths short (≤ ~60 characters inside the repo).
