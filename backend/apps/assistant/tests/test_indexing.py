from datetime import UTC, datetime
from pathlib import Path
from unicodedata import normalize

import pytest
from django.db import connection
from django.test.utils import CaptureQueriesContext

from apps.assistant import selectors
from apps.assistant.adapters import UnconfiguredEmbedder
from apps.assistant.models import Chunk
from apps.reader import scan_hooks, sources
from apps.reader.adapters import LocalFolder
from apps.reader.models import Page
from apps.reader.services import scan_source
from shared.privacy import PrivacyMode, Sensitivity

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 16, tzinfo=UTC)


@pytest.fixture
def source(tmp_path: Path) -> sources.Source:
    return sources.Source("ideaverse", "Ideaverse", tmp_path, Sensitivity.PUBLIC)


def _rows(cursor_sql: str) -> list[tuple[object, ...]]:
    with connection.cursor() as cursor:
        cursor.execute(cursor_sql)
        return list(cursor.fetchall())


def test_scan_indexes_normalized_chunks_and_rescan_leaves_them_untouched(
    source: sources.Source, tmp_path: Path
) -> None:
    (tmp_path / "Gió Lớn.md").write_text("# Hướng Bắc\nNhiều — Gió\n", encoding="utf-8")
    scan_source(source, now=NOW)

    assert _rows("SELECT title, path, body FROM assistant_words_public") == [
        ("gió lớn", "hướng bắc", "nhiều gió")
    ]
    assert _rows("SELECT title, path, body FROM assistant_words_all") == [
        ("gió lớn", "hướng bắc", "nhiều gió")
    ]
    with CaptureQueriesContext(connection) as queries:
        scan_source(source, now=NOW)
    writes = ("INSERT", "DELETE", "UPDATE")
    assert not any(
        row["sql"].startswith(writes) and "assistant_" in row["sql"]
        for row in queries.captured_queries
    )


def test_scan_indexes_decomposed_heading_and_body_as_searchable_nfc(
    source: sources.Source, tmp_path: Path
) -> None:
    text = normalize("NFD", "Linh văn")
    (tmp_path / "Map.md").write_text(f"# {text}\n{text}", encoding="utf-8")
    scan_source(source, now=NOW)

    assert _rows("SELECT path, body FROM assistant_words_public") == [("linh văn", "linh văn")]
    result = selectors.search_vault(
        "Linh văn",
        mode=PrivacyMode.PUBLIC,
        embedder=UnconfiguredEmbedder(),
        scope=selectors.SearchScope.PAGES,
    )
    [hit] = result.results
    assert (hit.heading, hit.path, hit.excerpt) == (1, "Linh văn", "Linh văn")


def test_scan_reuses_vectors_when_chunks_move_or_keep_their_text(
    source: sources.Source, tmp_path: Path
) -> None:
    file = tmp_path / "Story.md"
    file.write_text("# North\nold\n# South\nkept\n# West\nalso kept", encoding="utf-8")
    scan_source(source, now=NOW)
    for index, row in enumerate(Chunk.objects.order_by("order")):
        Chunk.objects.filter(pk=row.pk).update(vector=bytes([index]), vector_model="old-model")
    west = Chunk.objects.get(heading=3)

    file.write_text("# South\nkept\n# North\nnew\n# West\nalso kept", encoding="utf-8")
    scan_source(source, now=NOW)
    assert list(Chunk.objects.order_by("order").values_list("body", "vector", "vector_model")) == [
        ("kept", b"\x01", "old-model"),
        ("new", None, ""),
        ("also kept", b"\x02", "old-model"),
    ]
    assert Chunk.objects.get(heading=3).pk == west.pk


def test_removed_and_renamed_pages_have_no_old_fts_rows(
    source: sources.Source, tmp_path: Path
) -> None:
    old = tmp_path / "Old.md"
    old.write_text("same", encoding="utf-8")
    gone = tmp_path / "Gone.md"
    gone.touch()
    scan_source(source, now=NOW)
    old_ids = set(Chunk.objects.values_list("page_id", flat=True))

    old.rename(tmp_path / "New.md")
    gone.unlink()
    scan_source(source, now=NOW)

    assert Chunk.objects.get().page_id not in old_ids
    assert _rows("SELECT title FROM assistant_words_all") == [("new",)]
    assert _rows("SELECT title FROM assistant_words_public") == [("new",)]


def test_unreadable_keeps_chunks_but_invalid_encoding_and_oversize_use_title(
    source: sources.Source, tmp_path: Path
) -> None:
    file = tmp_path / "Draft.md"
    file.write_text("# Draft\nKeep", encoding="utf-8")
    scan_source(source, now=NOW)
    original = Chunk.objects.get()

    class Unreadable(LocalFolder):
        def read(self, path: str) -> bytes:
            raise OSError

    scan_source(source, now=NOW, folder=Unreadable(tmp_path))
    assert Chunk.objects.get().pk == original.pk
    assert Chunk.objects.get().body == "Keep"

    for raw in (b"\xff", b"a" * (2 * 1024 * 1024 + 1)):
        file.write_bytes(raw)
        scan_source(source, now=NOW)
        assert (Chunk.objects.get().heading, Chunk.objects.get().body) == (None, "")


def test_index_hook_failure_rolls_back_both_indexes(
    source: sources.Source, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    file = tmp_path / "Draft.md"
    file.touch()
    scan_source(source, now=NOW)
    before = Chunk.objects.get()

    def fail(source_key: str, pages: object) -> None:
        raise RuntimeError("fixture error")

    monkeypatch.setattr(scan_hooks, "_hooks", list(scan_hooks.hooks()))
    scan_hooks.register(fail)
    file.rename(tmp_path / "Renamed.md")
    with pytest.raises(RuntimeError, match="fixture error"):
        scan_source(source, now=NOW)

    assert Page.objects.get().title == "Draft"
    assert Chunk.objects.get().pk == before.pk
    assert _rows("SELECT title FROM assistant_words_all") == [("draft",)]


def test_rescan_reflags_without_reading_the_page(
    source: sources.Source, tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "CANARY-PRIVATE.md").touch()
    scan_source(source, now=NOW)

    class Unreadable(LocalFolder):
        def read(self, path: str) -> bytes:
            raise OSError

    for sensitivity, expected in (
        (Sensitivity.PRIVATE, []),
        (Sensitivity.PUBLIC, [("canary private",)]),
    ):
        config = (sources.Source(source.key, source.label, source.root, sensitivity),)
        monkeypatch.setattr(sources, "configured", lambda config=config: config)
        scan_source(source, now=NOW, folder=Unreadable(tmp_path))
        assert Chunk.objects.get().sensitivity == sensitivity
        assert _rows("SELECT title FROM assistant_words_public") == expected
        assert _rows("SELECT title FROM assistant_words_all") == [("canary private",)]
