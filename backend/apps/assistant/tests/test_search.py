from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

import pytest
from django.db import connection, transaction
from django.test import Client, override_settings
from django.test.utils import CaptureQueriesContext
from hypothesis import HealthCheck, example, given, settings
from hypothesis import strategies as st

from apps.assistant import adapters, selectors
from apps.assistant.indexing import index_source
from apps.assistant.models import Chunk
from apps.assistant.tests.entries import FILM, KINDS, PLACE, STORY, entry, leftover_chunk
from apps.assistant.tests.ollama import ollama_stub
from apps.reader.models import Page
from apps.reader.scan_hooks import ScannedText
from apps.vault import services as vault
from apps.vault.models import Entry
from shared.privacy import PrivacyMode
from tests.helpers import make_owner_client, unlock

pytestmark = pytest.mark.django_db
NOW = datetime(2026, 12, 16, tzinfo=UTC)
PRIVATE = PrivacyMode.PRIVATE
API = "/api/assistant/search"


def search(text: str, *, embedder: adapters.Embedder) -> selectors.VaultSearch:
    return selectors.search_vault(text, embedder=embedder, scope=selectors.SearchScope.ALL)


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


@override_settings(EMBED_MODEL="qwen3-embedding:0.6b")
def test_search_sends_only_the_query_with_the_qwen_instruction() -> None:
    page = _add("ideaverse", "Key Hill", "body")
    _vector(page.pk, [1.0, 0.0], model="qwen3-embedding:0.6b")

    class RecordingEmbedder:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            assert texts == [
                "Instruct: Given a question or search words, retrieve note passages "
                "that answer or match them\nQuery:key"
            ]
            return [[1.0, 0.0]]

    assert search("KEY?", embedder=RecordingEmbedder()).words_only is None


def test_words_search_is_weighted_or_diacritic_sensitive_and_exact_title_first() -> None:
    _add("ideaverse", "Khác", "# Bản đồ\nvăn", "CORE")
    _add("ideaverse", "Linh Núi", "another")
    exact = _add("ideaverse", "Linh Văn", "extra")
    _add("ideaverse", "Accentless", "linh van")

    result = search("Linh văn", embedder=Meaning())

    assert result.words_only == "no_vectors"
    assert len(result.results) == 4
    assert result.results[0].id == exact.pk
    assert [hit.title for hit in result.results][1:3] == ["Linh Núi", "Accentless"]
    assert [hit.title for hit in search("van", embedder=Meaning()).results] == ["Accentless"]


def test_fusion_breaks_equal_rank_sums_by_words_then_keeps_meaning_only() -> None:
    first = _add("ideaverse", "Key Hill", "body")
    second = _add("ideaverse", "Other Hill", "# Sư phụ\nkey")
    third = _add("ideaverse", "Third", "# Nghĩa\nno match")
    _vector(first.pk, [0.0, 1.0])
    _vector(second.pk, [1.0, 0.0])
    _vector(third.pk, [-1.0, 0.0])

    result = search("key", embedder=Meaning())

    assert result.words_only is None
    assert [hit.id for hit in result.results] == [first.pk, second.pk, third.pk]
    assert [hit.heading for hit in result.results] == [None, 1, 1]


@pytest.mark.parametrize(
    ("error", "reason"),
    [
        (adapters.OllamaNotConfigured, "not_configured"),
        (adapters.OllamaBusy, "busy"),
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

    result = search(query, embedder=Failed())
    assert result.words_only == reason
    assert [hit.id for hit in result.results] == [page.pk]
    note = selectors.note_for(result.words_only)
    assert note is not None
    assert note.startswith("Chỉ tìm theo từ:")
    if reason == "busy":
        assert note == (
            "Chỉ tìm theo từ: Ollama trả lời chậm (đang bận hoặc đang nạp model). "
            "Thử lại sau ít phút."
        )
    assert query not in caplog.text


@pytest.mark.parametrize("query", ["", "?!\t", "a" * 201])
def test_invalid_queries_skip_embedding_even_when_vectors_exist(query: str) -> None:
    page = _add("ideaverse", "Valid", "body")
    _vector(page.pk, [1.0, 0.0])

    class Never:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            pytest.fail("Invalid query sent to Ollama")

    result = search(query, embedder=Never())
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

    result = search("needle", embedder=Meaning())

    assert len({hit.id for hit in result.results}) == len(result.results) == 20
    first = next(hit for hit in result.results if hit.id == page.pk)
    assert (first.location, first.path, first.heading) == (
        "Ideaverse / CORE / Maps",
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

    result = search("compass", embedder=Meaning())
    assert result.words_only == "no_vectors"
    assert result.results[0].excerpt == "a" * 200 + "…"
    assert selectors.index_counts().with_vector == 0


def test_page_chunks_show_whatever_the_source_and_only_while_the_page_exists() -> None:
    for source in ("ideaverse", "unknown"):
        _add(source, f"Page of {source}", "body")
    gone = _add("ideaverse", "Gone", "body")
    Page.objects.filter(pk=gone.pk).delete()  # its chunk stays until the index step

    shown = set(selectors.visible_chunks().values_list("title", flat=True))
    assert shown == {"Page of ideaverse", "Page of unknown"}
    assert selectors.index_counts().chunks == 2


@settings(
    max_examples=20, deadline=None, suppress_health_check=[HealthCheck.function_scoped_fixture]
)
@given(
    query=st.one_of(
        st.text(max_size=210), st.sampled_from(["rare common", "common", "rare", "canary", "a b"])
    ),
    leftover=st.booleans(),
    public_vectors=st.booleans(),
    scope=st.sampled_from(["all", "pages", *KINDS]),
)
@example(query="rare common", leftover=True, public_vectors=True, scope="all")
@transaction.atomic
def test_an_answer_is_the_same_without_the_nsfw_entries(
    query: str, leftover: bool, public_vectors: bool, scope: str
) -> None:
    for tag, body in (("A", "rare"), ("B", "common common"), ("C", "a b")):
        page = _add("ideaverse", tag, body)
        if public_vectors:
            _vector(page.pk, [1.0, 0.0])
    private_ids = []
    for kind in KINDS:
        public = entry(kind, f"Public {kind}", review="rare common")
        hidden = entry(kind, f"CANARY-PRIVATE {kind}", review="rare " * 20, nsfw=True)
        private_ids.append(hidden.pk)
        if leftover:  # planted by hand: their words and vectors must not count either
            for _ in range(3):
                leftover_chunk(hidden, "CANARY-PRIVATE rare " * 29, vector=[1.0, 0.0])
        if public_vectors:
            _vector(public.pk, [0.0, 1.0])
    scope_value = selectors.SearchScope(scope)
    before = selectors.search_vault(query, embedder=Meaning(), scope=scope_value)
    counts = selectors.index_counts()
    Entry.objects.filter(pk__in=private_ids).delete()
    assert not Chunk.objects.filter(page_id__in=private_ids).exists()
    assert before == selectors.search_vault(query, embedder=Meaning(), scope=scope_value)
    assert counts == selectors.index_counts()
    transaction.set_rollback(True)


def test_leftover_chunks_of_an_nsfw_entry_do_not_change_the_order_of_results() -> None:
    # Over the whole table "quartz" is common and "amber" rare; over the shown chunks it
    # is the other way round, so BM25 over all rows would swap the two pages.
    _add("ideaverse", "One", "quartz")
    _add("ideaverse", "Two", "amber")
    for index in range(6):
        _add("ideaverse", f"Amber {index}", "amber amber amber amber")
    before = search("quartz amber", embedder=Meaning())
    hidden = entry(STORY, "CANARY-PRIVATE", nsfw=True)
    for _ in range(40):
        leftover_chunk(hidden, "CANARY-PRIVATE quartz")

    [raw_first, *_] = adapters.words_match(
        "quartz amber", visible=Chunk.objects.all(), ranked=selectors.visible_chunks()
    )
    assert Chunk.objects.get(number=raw_first).title != "One"  # the rows would matter
    assert before.results[0].title == "One"
    assert search("quartz amber", embedder=Meaning()) == before


def test_search_api_shape_is_the_same_with_the_pin() -> None:
    public = _add("ideaverse", "Public map", "# North\nneedle")
    entry(STORY, "CANARY-PRIVATE needle", nsfw=True)
    client = make_owner_client()

    response = client.post(API, {"text": "needle"}, content_type="application/json")

    assert response.status_code == 200
    assert response.json() == {
        "results": [
            {
                "kind": "page",
                "id": str(public.pk),
                "title": "Public map",
                "location": "Ideaverse",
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
    unlocked = client.post(API, {"text": "needle"}, content_type="application/json")
    assert unlocked.json() == response.json()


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


@pytest.mark.parametrize("scope", ["pages", *KINDS])
def test_scoped_words_keep_corpus_ranking_without_temp_table(scope: str) -> None:
    _add("ideaverse", "First page", "Quartz")
    _add("ideaverse", "Second page", "Quartz Quartz")
    for kind in KINDS:
        entry(kind, "Quartz sample", review="quartz")
        entry(kind, "Another sample", review="quartz quartz")
    words = adapters.UnconfiguredEmbedder()
    before = selectors.search_vault("quartz", embedder=words, scope=selectors.SearchScope.ALL)
    with CaptureQueriesContext(connection) as captured:
        after = selectors.search_vault("quartz", embedder=words, scope=selectors.SearchScope(scope))
    assert not any(
        "CREATE VIRTUAL TABLE temp." in query["sql"] for query in captured.captured_queries
    )
    expected_kind = "page" if scope == "pages" else scope
    assert [hit.id for hit in after.results] == [
        hit.id for hit in before.results if hit.kind == expected_kind
    ]
    assert after.results


def test_rank_chunks_refuses_hidden_candidates_even_with_vectors() -> None:
    shown = _add("ideaverse", "Visible", "Quartz")
    hidden = entry(STORY, "CANARY-PRIVATE", review="Quartz", nsfw=True)
    _vector(shown.pk, [1.0, 0.0])
    leftover_chunk(hidden, "CANARY-PRIVATE Quartz", vector=[1.0, 0.0])
    candidates = Chunk.objects.all()
    vector = selectors.query_vector("quartz", embedder=Meaning(), candidates=candidates, timeout=10)
    ranked = selectors.rank_chunks("quartz", candidates=candidates, vector=vector)
    assert {chunk.page_id for chunk in ranked.hits} == {shown.pk}


def test_search_api_entry_shape_default_exact_title_and_scope_validation() -> None:
    _add("ideaverse", "A Quartz page", "quartz " * 50)
    exact = entry(STORY, "Quartz", review="A story")
    hidden = entry(FILM, "CANARY-PRIVATE Quartz", nsfw=True)
    place = entry(PLACE, "Quartz Café")
    client = make_owner_client()

    results = client.post(API, {"text": "Quartz"}, content_type="application/json").json()[
        "results"
    ]
    assert results[0] == {
        "kind": STORY,
        "id": str(exact.pk),
        "title": "Quartz",
        "location": "Truyện",
        "heading": None,
        "anchor": None,
        "path": "Nhận xét",
        "excerpt": "A story",
    }
    assert {row["kind"] for row in results} == {"page", STORY, PLACE}
    assert str(hidden.pk) not in {row["id"] for row in results}
    scoped = client.post(API, {"text": "Quartz", "scope": PLACE}, content_type="application/json")
    assert [row["id"] for row in scoped.json()["results"]] == [str(place.pk)]
    assert (
        client.post(
            API, {"text": "Quartz", "scope": "bad"}, content_type="application/json"
        ).status_code
        == 422
    )


@pytest.mark.parametrize("public_vector", [False, True])
def test_hide_during_embedding_recomputes_rank_and_vector_status(public_vector: bool) -> None:
    visible = entry(STORY, "Cloud Sword")
    hidden = entry(STORY, "CANARY-PRIVATE draft", review="x" * (1500 * 51))
    if public_vector:
        _vector(visible.pk, [0.0, 1.0])
    _vector(hidden.pk, [1.0, 0.0])

    class HideDuringEmbedding:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            vault.set_nsfw(hidden.pk, mode=PRIVATE, nsfw=True, now=NOW)
            return [[1.0, 0.0]]

    result = search("unmatchedquery", embedder=HideDuringEmbedding())

    assert [hit.id for hit in result.results] == ([visible.pk] if public_vector else [])
    assert result == search("unmatchedquery", embedder=Meaning())


def test_search_api_requires_csrf() -> None:
    login = make_owner_client()
    csrf_client = Client(enforce_csrf_checks=True)
    csrf_client.cookies.update(login.cookies)

    assert (
        csrf_client.post(API, {"text": "map"}, content_type="application/json").status_code == 403
    )


def test_search_api_embeds_query_on_cpu() -> None:
    page = _add("ideaverse", "Public map", "# North\nneedle")
    _vector(page.pk, [1.0, 0.0])
    client = make_owner_client()

    with (
        ollama_stub(lambda texts: [[1.0, 0.0] for _ in texts]) as (url, requests),
        override_settings(OLLAMA_URL=url),
    ):
        response = client.post(API, {"text": "needle"}, content_type="application/json")

    assert response.status_code == 200
    assert response.json()["words_only"] is None
    assert requests == [
        (
            "/api/embed",
            {
                "model": "bge-m3:latest:local",
                "input": ["needle"],
                "truncate": True,
                "options": {"num_gpu": 0},
            },
        )
    ]
