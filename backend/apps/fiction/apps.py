from django.apps import AppConfig


class FictionConfig(AppConfig):
    name = "apps.fiction"
    label = "fiction"  # permanent (ADR-0001)
    verbose_name = "Truyện"

    def ready(self) -> None:
        from apps.assistant.entry_sources import register as register_chunks
        from apps.fiction.chunk_sources import fiction_chunks
        from apps.fiction.exports import EXPORTER
        from apps.fiction.imports import IMPORTER
        from apps.fiction.models import Fiction
        from apps.fiction.search_sources import fiction_text
        from apps.portability.exporters import register as register_export
        from apps.portability.importers import register as register_import
        from apps.vault.kinds import register as register_kind
        from apps.vault.search_sources import register as register_source

        register_kind(Fiction.entry_kind(), public_by_default=True)  # brief §6.1: PUBLIC
        register_source(Fiction.entry_kind(), fiction_text)
        register_chunks(Fiction.entry_kind(), fiction_chunks)
        register_export(EXPORTER)
        register_import(IMPORTER)
