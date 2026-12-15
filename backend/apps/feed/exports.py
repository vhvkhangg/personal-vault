from collections.abc import Iterator

from django.utils import timezone

from apps.feed import selectors
from apps.portability.exporters import Exporter, ExportRow
from apps.vault import selectors as vault
from shared.privacy import PrivacyMode, Sensitivity


def source_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    sources = selectors.list_sources(mode=mode)
    tags = vault.tags_by_entry(sources, mode=mode)
    for source in sources:
        yield ExportRow(
            cells=(
                getattr(source, vault.PRIMARY_NAME, None) or "",
                source.url,
                ", ".join(tags.get(source.pk, [])),
                "★" if source.favorite else "",
            ),
            private=vault.annotated_sensitivity(source) is not Sensitivity.PUBLIC,
        )


def article_rows(*, mode: PrivacyMode) -> Iterator[ExportRow]:
    articles = selectors.list_articles(mode=mode)
    tags = vault.tags_by_entry(articles, mode=mode)
    for article in articles:
        yield ExportRow(
            cells=(
                getattr(article, vault.PRIMARY_NAME, None) or "",
                article.site,
                article.url,
                timezone.localtime(article.published_at).strftime("%d/%m/%Y")
                if article.published_at
                else "",
                ", ".join(tags.get(article.pk, [])),
                "★" if article.favorite else "",
                timezone.localtime(article.created_at).strftime("%d/%m/%Y"),
                " ".join(article.summary.split()),
            ),
            private=vault.annotated_sensitivity(article) is not Sensitivity.PUBLIC,
        )


SOURCES_EXPORTER = Exporter(
    module="feed-sources", title="Nguồn tin", columns=("Tên", "Địa chỉ RSS", "Tag", "Yêu thích"),
    rows=source_rows,
)  # fmt: skip
ARTICLES_EXPORTER = Exporter(
    module="articles", title="Bài đã lưu",
    columns=("Tiêu đề", "Trang", "Link", "Ngày đăng", "Tag", "Yêu thích", "Lưu lúc", "Tóm tắt"),
    rows=article_rows,
)  # fmt: skip
