---
name: migration-review
description: Review new or changed Django migrations for safety (adapted from ECC database-migrations). Use whenever a diff adds or edits files under migrations/.
---

1. **Never edit a committed migration.** Add a new one. (The `guard_paths` hook asks.)
2. Run `uv run python backend/manage.py makemigrations --check --dry-run`: no missing
   migrations.
3. Read each new migration and classify it:
   - **Schema, additive** (new model, nullable field, index): fine.
   - **Destructive** (drop/rename model or field, narrowing a type, new NOT NULL without
     default, new unique constraint on existing data): **ask the owner first**.
   - **Data migration** (`RunPython`): **ask the owner first**. It must call plain
     functions defined in the migration (use `apps.get_model`, never import app models
     or services), be idempotent, and provide a reverse function or
     `RunPython.noop` with a comment explaining why.
4. Forward and backward must both work. Extend `backend/tests/test_migrations.py` if the
   new migration needs more than "to zero and back" (for example a data migration), and
   run it: `uv run pytest backend/tests/test_migrations.py`.
5. SQLite specifics: Django rebuilds the table for many `ALTER`s. For large tables note
   the expected time; FTS5 virtual tables and triggers live in `RunSQL` with a matching
   `reverse_sql`.
6. Renames of an app label or model `db_table` are on the ask-first list.
7. Report: each migration, its class, forward/backward result, anything needing the
   owner.
