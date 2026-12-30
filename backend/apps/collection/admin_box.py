"""The box "Nằm trong bộ sưu tập" on every entry's admin page (`vault.entry_boxes`)."""

from django.urls import reverse
from django.utils.html import format_html_join

from apps.collection import selectors
from apps.collection.models import Collection
from apps.vault.models import Entry
from shared.privacy import PrivacyMode

HELD_IN_TITLE = "Nằm trong bộ sưu tập"


def held_in_box(entry: Entry, mode: PrivacyMode) -> str | None:
    if entry.kind == Collection.entry_kind():
        return None  # a collection holds no collection
    links = (
        (
            reverse("admin:collection_collection_change", args=[held.id]),
            held.name or "—",
            " (tự đầy)" if held.filled else "",
        )
        for held in selectors.collections_holding(entry.pk, mode=mode)
    )
    # Not a comma: a name may hold one.
    return format_html_join(" · ", '<a href="{}">{}</a>{}', links) or "—"
