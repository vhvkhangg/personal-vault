from django.apps import AppConfig


class CollectionConfig(AppConfig):
    name = "apps.collection"
    label = "collection"  # permanent (ADR-0001)
    verbose_name = "Bộ sưu tập"

    def ready(self) -> None:
        from apps.collection.exports import EXPORTER
        from apps.collection.models import Collection
        from apps.collection.search_sources import collection_text
        from apps.portability.exporters import register as register_export
        from apps.vault.kinds import register as register_kind
        from apps.vault.search_sources import register as register_source

        register_kind(Collection.entry_kind(), public_by_default=True)
        register_source(Collection.entry_kind(), collection_text)
        register_export(EXPORTER)
