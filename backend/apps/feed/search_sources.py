"""Only the article's own fields feed its search document."""

from __future__ import annotations

from collections.abc import Iterable
from typing import TYPE_CHECKING

from apps.feed.models import Article

if TYPE_CHECKING:
    from apps.vault.models import Entry


def article_text(entry: Entry) -> Iterable[str]:
    row = Article.objects.filter(pk=entry.pk).values_list("summary", "site").first()
    return row or ()
