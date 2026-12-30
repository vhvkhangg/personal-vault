from django.apps import AppConfig


class LocationConfig(AppConfig):
    name = "apps.location"
    label = "location"  # permanent (ADR-0001)
    verbose_name = "Địa điểm"

    def ready(self) -> None:
        from apps.assistant.entry_sources import register as register_chunks
        from apps.location.chunk_sources import place_chunks
        from apps.location.exports import EXPORTER
        from apps.location.imports import IMPORTER
        from apps.location.models import Place, PlaceStatus
        from apps.location.search_sources import place_text
        from apps.portability.exporters import register as register_export
        from apps.portability.importers import register as register_import
        from apps.sync.hooks import register_amounts, register_together
        from apps.vault.entry_statuses import register as register_statuses
        from apps.vault.kinds import register as register_kind
        from apps.vault.search_sources import register as register_source

        register_kind(Place.entry_kind())
        register_statuses(
            Place.entry_kind(),
            PlaceStatus.choices,
            lambda statuses: Place.objects.filter(status__in=statuses).values("pk"),
        )
        register_source(Place.entry_kind(), place_text)
        register_chunks(Place.entry_kind(), place_chunks)
        register_export(EXPORTER)
        register_import(IMPORTER)
        register_together(
            (
                "location.place.street",
                "location.place.ward_id",
                "location.place.province_id",
                "location.place.country_id",
            ),
            ("location.place.latitude", "location.place.longitude"),
            (
                "location.place.price_low",
                "location.place.price_high",
                "location.place.currency_id",
            ),
        )
        register_amounts(
            {
                ("location.place", "price_low"): ("currency",),
                ("location.place", "price_high"): ("currency",),
            }
        )
