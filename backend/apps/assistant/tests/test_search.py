from datetime import UTC, datetime
from itertools import product
from uuid import UUID

import pytest
from django.db import transaction
from django.test import Client
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from apps.assistant import adapters, selectors
from apps.assistant.indexing import index_source
from apps.assistant.models import Chunk
from apps.reader import sources
from apps.reader.models import Page
from apps.reader.scan_hooks import ScannedText
from shared.privacy import PrivacyMode, Sensitivity
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 16, tzinfo=UTC)
PUBLIC = PrivacyMode.PUBLIC
PRIVATE = PrivacyMode.PRIVATE
API = "/api/assistant/search"


def _add(source: str, title: str, text: str, folder: str = "") -> Page:
    page = Page.objects.create(
        source=source,
        path=f"{title}.md",
        title=title,
        folder=folder,
        position=1,
        size=len(text),
        modified_at=NOW,
        scanned_at=NOW,
    )
    pages = [
        ScannedText(row.page_id, row.title, None)
        for row in Chunk.objects.filter(source=source).order_by("number")
    ]
    index_source(source, [*pages, ScannedText(page.pk, title, text)])
    return page


def _vector(page_id: UUID, vector: list[float], *, model: str = "bge-m3") -> None:
    Chunk.objects.filter(page_id=page_id).update(vector=adapters.pack(vector), vector_model=model)


class Meaning:
    def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
        assert len(texts) == 1
        assert timeout == 10
        return [[1.0, 0.0]]


def test_words_search_is_weighted_or_diacritic_sensitive_and_exact_title_first() -> None:
    _add("ideaverse", "Khác", "# Bản đồ\nvăn", "CORE")
    _add("ideaverse", "Linh Núi", "another")
    exact = _add("ideaverse", "Linh Văn", "extra")
    _add("ideaverse", "Accentless", "linh van")

    result = selectors.search_pages("Linh văn", mode=PUBLIC, embedder=Meaning())

    assert result.words_only == "no_vectors"
    assert len(result.results) == 4
    assert result.results[0].page_id == exact.pk
    assert [hit.title for hit in result.results][1:3] == ["Linh Núi", "Accentless"]
    assert [
        hit.title for hit in selectors.search_pages("van", mode=PUBLIC, embedder=Meaning()).results
    ] == ["Accentless"]


def test_fusion_breaks_equal_rank_sums_by_words_then_keeps_meaning_only() -> None:
    first = _add("ideaverse", "Key Hill", "body")
    second = _add("ideaverse", "Other Hill", "# Sư phụ\nkey")
    third = _add("ideaverse", "Third", "# Nghĩa\nno match")
    _vector(first.pk, [0.0, 1.0])
    _vector(second.pk, [1.0, 0.0])
    _vector(third.pk, [-1.0, 0.0])

    result = selectors.search_pages("key", mode=PUBLIC, embedder=Meaning())

    assert result.words_only is None
    assert [hit.page_id for hit in result.results] == [first.pk, second.pk, third.pk]
    assert [hit.heading for hit in result.results] == [None, 1, 1]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (adapters.OllamaNotConfigured, "not_configured"),
        (adapters.OllamaUnavailable, "unavailable"),
        (adapters.EmbedModelMissing, "model_missing"),
        (adapters.OllamaFailed, "failed"),
    ],
)
def test_ollama_error_falls_back_to_identical_word_hits(
    error: type[adapters.OllamaError], reason: str, caplog: pytest.LogCaptureFixture
) -> None:
    query = "SensitiveQuery"
    page = _add("ideaverse", "Visible", f"# Draft\n{query}")
    _vector(page.pk, [1.0, 0.0])

    class Failed:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            exception = adapters.OllamaFailed(500) if error is adapters.OllamaFailed else error()
            raise exception

    result = selectors.search_pages(query, mode=PUBLIC, embedder=Failed())
    assert result.words_only == reason
    assert [hit.page_id for hit in result.results] == [page.pk]
    note = selectors.note_for(result.words_only)
    assert note is not None
    assert note.startswith("Chỉ tìm theo từ:")
    assert query not in caplog.text


@pytest.mark.parametrize("query", ["", "?!\t", "a" * 201])
def test_invalid_queries_skip_embedding_even_when_vectors_exist(query: str) -> None:
    page = _add("ideaverse", "Valid", "body")
    _vector(page.pk, [1.0, 0.0])

    class Never:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            pytest.fail("Invalid query sent to Ollama")

    result = selectors.search_pages(query, mode=PUBLIC, embedder=Never())
    assert result.results == []
    assert result.words_only is None


def test_pages_cap_dedup_and_excerpt_window() -> None:
    page = _add(
        "ideaverse",
        "Best Needle",
        "# First\n" + "old " * 40 + "needle\n" + "tail " * 80 + "\n# Second\nneedle",
        "CORE/Maps",
    )
    Chunk.objects.filter(page_id=page.pk, heading=1).update(
        vector=adapters.pack([1.0, 0.0]), vector_model="bge-m3"
    )
    for index in range(24):
        _add("ideaverse", f"Page {index}", "needle")

    result = selectors.search_pages("needle", mode=PUBLIC, embedder=Meaning())

    assert len({hit.page_id for hit in result.results}) == len(result.results) == 20
    first = next(hit for hit in result.results if hit.page_id == page.pk)
    assert (first.source_label, first.folder, first.path, first.heading) == (
        "Ideaverse",
        "CORE/Maps",
        "First",
        1,
    )
    assert first.excerpt.startswith("…")
    assert first.excerpt.endswith("…")
    assert "needle tail" in first.excerpt
    assert len(first.excerpt) <= 202
    assert "\n" not in first.excerpt


def test_excerpt_without_query_word_starts_at_beginning_and_counts_current_vectors() -> None:
    page = _add("ideaverse", "Compass", "# Draft\n" + "a" * 210)
    _vector(page.pk, [1.0, 0.0], model="old")

    result = selectors.search_pages("compass", mode=PUBLIC, embedder=Meaning())
    assert result.words_only == "no_vectors"
    assert result.results[0].excerpt == "a" * 200 + "…"
    assert selectors.index_counts(mode=PUBLIC).with_vector == 0


@pytest.mark.parametrize(
    ("mode", "source", "flag"),
    list(
        product(
            (PUBLIC, PRIVATE, None, "PRIVATE"),
            ("ideaverse", "unknown"),
            (Sensitivity.PUBLIC, Sensitivity.PRIVATE, ""),
        )
    ),
)
def test_visibility_checks_both_page_source_and_stored_sensitivity(
    mode: PrivacyMode, source: str, flag: str
) -> None:
    page = _add(source, "CANARY-PRIVATE", "CANARY-PRIVATE")
    Chunk.objects.filter(page_id=page.pk).update(sensitivity=flag)
    expected = mode is PRIVATE or (source == "ideaverse" and flag == Sensitivity.PUBLIC)

    assert selectors.visible_chunks(mode=mode).exists() is expected
    assert selectors.index_counts(mode=mode).chunks == int(expected)


@settings(
    max_examples=20, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    query=st.one_of(
        st.text(max_size=210), st.sampled_from(["rare common", "common", "rare", "canary", "a b"])
    ),
    stale=st.booleans(),
    public_vectors=st.booleans(),
)
@example(query="rare common", stale=True, public_vectors=True)
@transaction.atomic
def test_public_answer_is_invariant_under_private_deletion(
    query: str, stale: bool, public_vectors: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    for tag, body in (("A", "rare"), ("B", "common common"), ("C", "a b")):
        page = _add("ideaverse", tag, body)
        if public_vectors:
            _vector(page.pk, [1.0, 0.0])
    original = sources.configured()
    with monkeypatch.context() as patch:
        if stale:
            patch.setattr(
                sources,
                "configured",
                lambda: (
                    *original,
                    sources.Source("hidden", "Synthetic", None, Sensitivity.PUBLIC),
                ),
            )
        for index in range(5):
            hidden = _add("hidden", f"CANARY-PRIVATE {index}", "CANARY-PRIVATE rare " * 29)
            _vector(hidden.pk, [0.0, 1.0])
    before = selectors.search_pages(query, mode=PUBLIC, embedder=Meaning())
    index_source("hidden", [])
    Page.objects.filter(source="hidden").delete()
    assert before == selectors.search_pages(query, mode=PUBLIC, embedder=Meaning())
    transaction.set_rollback(True)


def test_search_api_shape_and_public_private_modes() -> None:
    public = _add("ideaverse", "Public map", "# North\nneedle")
    _add("unknown", "CANARY-PRIVATE", "CANARY-PRIVATE needle")
    client = make_owner_client()

    response = client.post(API, {"text": "needle"}, content_type="application/json")

    assert response.status_code == 200
    assert response.json() == {
        "results": [
            {
                "page_id": str(public.pk),
                "title": "Public map",
                "folder": "",
                "source_label": "Ideaverse",
                "heading": 1,
                "anchor": "h-1",
                "path": "North",
                "excerpt": "needle",
            }
        ],
        "words_only": "not_configured",
        "note": "Chỉ tìm theo từ: chưa đặt Ollama cho app này.",
    }
    unlock(client)
    assert (
        len(client.post(API, {"text": "needle"}, content_type="application/json").json()["results"])
        == 2
    )


@pytest.mark.parametrize("query", ["", "x" * 201])
def test_search_api_enforces_raw_length(query: str) -> None:
    client = make_owner_client()
    assert client.post(API, {"text": query}, content_type="application/json").status_code == 422


def test_search_api_returns_null_anchor_for_a_hit_without_a_heading() -> None:
    _add("ideaverse", "Map", "needle")
    client = make_owner_client()

    response = client.post(API, {"text": "needle"}, content_type="application/json")

    assert response.status_code == 200
    [hit] = response.json()["results"]
    assert hit["heading"] is None
    assert hit["anchor"] is None


def test_search_api_requires_csrf() -> None:
    login = make_owner_client()
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.cookies.update(login.cookies)

    assert (
        csrf_client.post(API, {"text": "map"}, content_type="application/json").status_code == 403
    )
