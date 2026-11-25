# ADR-0002: Custom user model from the first migration

Date: 2026-11-24 · Status: accepted

## Context
Django documents that switching `AUTH_USER_MODEL` after the first migration is hard:
every foreign key to the user and the migration history must be rewritten. The app is
single-user, but the privacy PIN and future per-user settings belong next to the user.

## Decision
`users.User` subclasses `AbstractUser` with a UUIDv7 primary key and no extra fields in
Phase 1. `AUTH_USER_MODEL = "users.User"` is set before the first `migrate`.

## Consequences
- PIN hash and other fields are added later by normal additive migrations.
- Code refers to the user with `get_user_model()` / `settings.AUTH_USER_MODEL`.
