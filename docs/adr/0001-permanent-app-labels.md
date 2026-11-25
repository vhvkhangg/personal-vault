# ADR-0001: Django app labels are permanent

Date: 2026-11-24 · Status: accepted

## Context
Django stores the app label in migration names, `django_migrations`, content types,
permissions and table names (`<label>_<model>`). Renaming an app later means rewriting
migrations and data on both machines, which also breaks sync bundles that name tables.

## Decision
The labels in the brief §6.1 (`users`, `vault`, `fiction`, `film`, `portability`,
`people`, `sync`, `finance`, `feed`, `location`, `media`, `knowledge`, `collection`,
`reader`, `assistant`, `journal`, `music`, `shopping`, `software`, `vocabulary`) are
final. Each app sets `label` explicitly in its `AppConfig`. Python package path:
`backend/apps/<label>/`, module name `apps.<label>`.

## Consequences
- A new app needs the owner to approve its label (`/new-module`).
- Renaming needs the owner and a written migration plan.
