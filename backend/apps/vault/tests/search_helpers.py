"""Shared helpers for the search tests. Synthetic data only."""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
from uuid import UUID

from django.db import connection

from apps.vault import search_sources, services
from apps.vault.models import Entry, NameLanguage
from apps.vault.tests.factories import MARKABLE_KIND, make_entry
from shared.privacy import PrivacyMode

T0 = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
OTHER_MODULE_KIND = "canarytest.canarynote"  # a kind in a second module


def named(*names: str, kind: str = MARKABLE_KIND, nsfw: bool = False, at: datetime = T0) -> Entry:
    """An entry with these names (the first is primary); adding names indexes it."""
    entry = make_entry(kind=kind, nsfw=nsfw)
    for position, name in enumerate(names):
        services.add_name(
            entry.pk,
            mode=PrivacyMode.PRIVATE,
            text=name,
            language=NameLanguage.VI,
            primary=position == 0,
            now=at,
        )
    entry.refresh_from_db()
    return entry


def index_rows(entry_id: UUID) -> list[tuple[str, str]]:
    """(names, other) of the entry's row in the words table."""
    with connection.cursor() as cursor:
        cursor.execute(
            "SELECT names, other FROM vault_search_words WHERE entry_id = %s", [entry_id.hex]
        )
        return [(str(names), str(other)) for names, other in cursor.fetchall()]


def all_index_rows() -> list[tuple[str, ...]]:
    with connection.cursor() as cursor:
        rows = []
        for table in ("vault_search_words", "vault_search_trigram"):
            cursor.execute(f"SELECT entry_id, names, other FROM {table} ORDER BY entry_id")  # noqa: S608 - fixed names
            rows += [(table, *map(str, row)) for row in cursor.fetchall()]
        cursor.execute("SELECT entry_id FROM vault_search_document ORDER BY entry_id")
        rows += [("vault_search_document", str(row[0])) for row in cursor.fetchall()]
        return rows


@contextmanager
def registered_source(kind: str, source: search_sources.Source) -> Iterator[None]:
    saved = dict(search_sources.REGISTRY)
    search_sources.register(kind, source)
    try:
        yield
    finally:
        search_sources.REGISTRY.clear()
        search_sources.REGISTRY.update(saved)
