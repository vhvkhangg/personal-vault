from django.apps import AppConfig


class FeedConfig(AppConfig):
    name = "apps.feed"
    label = "feed"  # permanent (ADR-0001)
    verbose_name = "Nguồn tin"

    def ready(self) -> None:
        from apps.feed.exports import ARTICLES_EXPORTER, SOURCES_EXPORTER
        from apps.feed.models import Article, Source
        from apps.feed.search_sources import article_text
        from apps.feed.services import check_source_restore
        from apps.feed.sync_checks import check_edited_source
        from apps.portability.exporters import register as register_export
        from apps.sync.hooks import register_together
        from apps.vault.delete_guards import register_restore
        from apps.vault.kinds import register as register_kind
        from apps.vault.record_checks import register_edit
        from apps.vault.search_sources import register as register_source

        register_kind(Source.entry_kind())
        register_kind(Article.entry_kind())
        register_source(Article.entry_kind(), article_text)
        register_export(SOURCES_EXPORTER)
        register_export(ARTICLES_EXPORTER)
        register_restore(Source.entry_kind(), check_source_restore)
        register_edit(Source, check_edited_source)
        register_together(("feed.article.url", "feed.article.site"))
