from django.apps import AppConfig


class FilmConfig(AppConfig):
    name = "apps.film"
    label = "film"  # permanent (ADR-0001)
    verbose_name = "Phim"

    def ready(self) -> None:
        from apps.assistant.entry_sources import register as register_chunks
        from apps.film.chunk_sources import film_chunks
        from apps.film.exports import EXPORTER
        from apps.film.imports import IMPORTER
        from apps.film.models import Film
        from apps.film.search_sources import film_text
        from apps.film.summaries import WORK_TEXT
        from apps.portability.exporters import register as register_export
        from apps.portability.importers import register as register_import
        from apps.portability.summaries.works import register as register_summary
        from apps.sync.hooks import register_together
        from apps.vault.entry_statuses import register as register_statuses
        from apps.vault.kinds import register as register_kind
        from apps.vault.models import ProgressStatus
        from apps.vault.search_sources import register as register_source

        register_kind(Film.entry_kind(), can_be_nsfw=True)
        register_statuses(
            Film.entry_kind(),
            ProgressStatus.choices,
            lambda statuses: Film.objects.filter(status__in=statuses).values("pk"),
        )
        register_source(Film.entry_kind(), film_text)
        register_chunks(Film.entry_kind(), film_chunks)
        register_export(EXPORTER)
        register_import(IMPORTER)
        register_summary(WORK_TEXT)
        register_together(
            ("film.episode.marked", "film.episode.note"),
            ("film.episode.season", "film.episode.number"),
        )
