# Plan: Phase 3 · slice 3 · Markdown export

Spec: [modules/portability.md](../modules/portability.md). Owner approved 2026-11-26.

## Goal
One markdown file per module (stories, films) with the main fields, PUBLIC only by
default, downloadable from the browser and from a box on the admin home page.

## Files
- `apps/portability/` — `exporters.py` (registry: `Exporter`, `ExportRow`, `register`),
  `render.py` (pure: cells, table, file text), `selectors.py` (`export_module`, mode and
  `include_private` rules), `api.py` (`/api/export`, `/api/export/{module}`),
  `templatetags/` + `templates/admin/index.html` (the "Xuất dữ liệu" box); no models.
- `apps/vault/selectors` — `names_by_entry`, `tags_by_entry` (one query each, by mode)
  and `annotated_sensitivity` exported for the "Riêng tư" column.
- `apps/fiction/exports.py`, `apps/film/exports.py` — rows from their own selectors,
  registered in `ready()`.
- Wiring: `INSTALLED_APPS` (before `django.contrib.admin`, for the template), router,
  import-linter layers and containers, `ALLOWED_NAMES` for `portability.exporters`, an
  architecture test that `portability` imports no feature app.
- Canary: probes for both endpoints and every module, with and without
  `include_private`; the differential check skips the export's time line.

## Tests first
`portability/tests/test_render.py` (escaping, empty table, order),
`test_export.py` (registry, unknown module, `include_private` rules, PRIVATE marks,
trash, PRIVATE tags left out, property test), `test_export_api.py` (headers, file names,
404/400, admin box); fiction and film exporter tests next to their apps.

## Risks
- Canary time grows again (two endpoints × modules); keep `include_private` probes to
  the module list, not every id.
