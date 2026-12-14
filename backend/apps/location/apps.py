from django.apps import AppConfig


class LocationConfig(AppConfig):
    name = "apps.location"
    label = "location"  # permanent (ADR-0001)
    verbose_name = "Địa điểm"

    def ready(self) -> None:
        from apps.location.exports import EXPORTER
        from apps.location.models import Place
        from apps.location.search_sources import place_text
        from apps.portability.exporters import register as register_export
        from apps.vault.kinds import register as register_kind
        from apps.vault.search_sources import register as register_source

        register_kind(Place.entry_kind(), public_by_default=True)
        register_source(Place.entry_kind(), place_text)
        register_export(EXPORTER)
