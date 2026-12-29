from django.apps import AppConfig


class KnowledgeConfig(AppConfig):
    name = "apps.knowledge"
    label = "knowledge"  # permanent (ADR-0001)
    verbose_name = "Ghi chú"

    def ready(self) -> None:
        from apps.knowledge.exports import EXPORTER
        from apps.knowledge.imports import IMPORTER
        from apps.knowledge.links import keep_linked_title, refresh_links
        from apps.knowledge.models import Note
        from apps.knowledge.pictures import pictures_in_text
        from apps.knowledge.search_sources import note_text
        from apps.media.services import register_in_text
        from apps.portability.exporters import register as register_export
        from apps.portability.importers import register as register_import
        from apps.vault.index_hooks import register as register_index
        from apps.vault.kinds import register as register_kind
        from apps.vault.name_keepers import register as register_keeper
        from apps.vault.search_sources import register as register_source

        register_kind(Note.entry_kind())
        register_source(Note.entry_kind(), note_text)
        register_index(refresh_links)
        register_keeper(Note.entry_kind(), keep_linked_title)
        register_in_text(
            Note.entry_kind(),
            lambda pictures: pictures_in_text({row.pk: row.entry_id for row in pictures}),
        )
        register_export(EXPORTER)
        register_import(IMPORTER)
