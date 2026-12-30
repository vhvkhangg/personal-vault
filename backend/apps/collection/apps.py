from django.apps import AppConfig


class CollectionConfig(AppConfig):
    name = "apps.collection"
    label = "collection"  # permanent (ADR-0001)
    verbose_name = "Bộ sưu tập"

    def ready(self) -> None:
        from apps.collection import services
        from apps.collection.admin_box import HELD_IN_TITLE, held_in_box
        from apps.collection.exports import EXPORTER
        from apps.collection.models import Collection
        from apps.collection.rules import OLD_RULE_TAG_LOST, named_records, rule_in_words
        from apps.collection.search_sources import collection_text
        from apps.portability.exporters import register as register_export
        from apps.sync.hooks import register_named, register_words
        from apps.vault.entry_boxes import register as register_box
        from apps.vault.kinds import register as register_kind
        from apps.vault.mark_hooks import register as register_mark_hook
        from apps.vault.search_sources import register as register_source

        register_kind(Collection.entry_kind(), can_be_nsfw=True)
        register_mark_hook(services.take_out_before_mark)
        register_box(HELD_IN_TITLE, held_in_box)
        register_source(Collection.entry_kind(), collection_text)
        register_export(EXPORTER)
        register_words("collection.collection", "rule", rule_in_words)
        register_named("collection.collection", "rule", named_records, when_lost=OLD_RULE_TAG_LOST)
