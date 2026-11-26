from django.apps import AppConfig


class FictionConfig(AppConfig):
    name = "apps.fiction"
    label = "fiction"  # permanent (ADR-0001)
    verbose_name = "Truyện"

    def ready(self) -> None:
        from apps.fiction.exports import EXPORTER
        from apps.fiction.models import Fiction
        from apps.fiction.search_sources import fiction_text
        from apps.portability.exporters import register as register_export
        from apps.vault.kinds import register as register_kind
        from apps.vault.search_sources import register as register_source

        register_kind(Fiction.entry_kind(), public_by_default=True)  # brief §6.1: PUBLIC
        register_source(Fiction.entry_kind(), fiction_text)
        register_export(EXPORTER)
