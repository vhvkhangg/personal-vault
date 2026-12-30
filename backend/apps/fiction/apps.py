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
        from apps.fiction.summaries import WORK_TEXT
        from apps.portability.exporters import register as register_export
        from apps.portability.importers import register as register_import
        from apps.portability.summaries.works import register as register_summary
        from apps.sync.hooks import register_together
        from apps.vault.entry_statuses import register as register_statuses
        from apps.vault.kinds import register as register_kind
        from apps.vault.models import ProgressStatus
        from apps.vault.search_sources import register as register_source

        register_kind(Fiction.entry_kind(), can_be_nsfw=True)
        register_statuses(
            Fiction.entry_kind(),
            ProgressStatus.choices,
            lambda statuses: Fiction.objects.filter(status__in=statuses).values("pk"),
        )
        register_source(Fiction.entry_kind(), fiction_text)
        register_chunks(Fiction.entry_kind(), fiction_chunks)
        register_export(EXPORTER)
        register_import(IMPORTER)
        register_summary(WORK_TEXT)
        register_together(
            ("fiction.fiction.volume_chapters", "fiction.fiction.chapter_count"),
            (
                "fiction.fiction.progress_volume",
                "fiction.fiction.progress_kind",
                "fiction.fiction.progress_number",
            ),
            ("fiction.chapter.marked", "fiction.chapter.note"),
            ("fiction.chapter.volume", "fiction.chapter.kind", "fiction.chapter.number"),
        )
