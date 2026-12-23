from itertools import product
from pathlib import Path

import pytest
from django.db import connection

from apps.assistant.adapters import UnconfiguredEmbedder, pack
from apps.assistant.indexing import index_source
from apps.assistant.models import Chunk
from apps.assistant.selectors import SearchScope, WordsOnly
from apps.assistant.tests.entries import FILM, NOW, STORY, entry
from apps.reader.models import Page
from apps.reader.services import scan_source
from apps.reader.sources import Source as ReaderSource
from apps.vault import services
from apps.vault.models import Tag
from shared.ids import new_id
from shared.privacy import PrivacyMode, Sensitivity

PRIVATE, PUBLIC = PrivacyMode.PRIVATE, PrivacyMode.PUBLIC
pytestmark = pytest.mark.django_db


def scan(root: Path, files: dict[str, str], *, key: str = "ideaverse") -> dict[str, Page]:
    for path, text in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    scan_source(ReaderSource(key, "Fixture", root, Sensitivity.PUBLIC), now=NOW)
    return {page.title: page for page in Page.objects.filter(source=key)}


def chapter(number: int, text: str) -> str:
    return f"---\nchapter: {number}\n---\n{text}"


def test_general_sources_have_canon_scope_skip_empty_and_cap_at_eight(tmp_path: Path) -> None:
    from apps.assistant.retrieval import gather_sources

    pages = scan(
        tmp_path,
        {
            "CORE/Jade.md": "# Rèn kiếm\nTìm Jade",
            "IDEAS/Draft.md": "Jade idea",
            "SANDBOX/Sketch.md": "Jade idea",
            "DOCS/Guide.md": "Jade excluded",
            "REFERENCE/Guide.md": "Jade excluded",
            "TEMPLATES/Jade template.md": "Jade excluded",
            "Jade root.md": "Jade excluded",
            "CORE/Jade empty.md": "",
        },
    )
    stories = [entry(STORY, f"Jade {n}", review="Jade review") for n in range(9)]
    embedder = UnconfiguredEmbedder()
    result = gather_sources(
        "Jade", mode=PUBLIC, scope=SearchScope.PAGES, page_id=None, embedder=embedder
    )
    assert {source.id for source in result.sources} == {
        pages[title].pk for title in ("Jade", "Draft", "Sketch")
    }
    assert {source.title: source.canon for source in result.sources} == {
        "Jade": "canon",
        "Draft": "not_canon",
        "Sketch": "not_canon",
    }
    assert all(source.body for source in result.sources)
    assert result.words_only is WordsOnly.NOT_CONFIGURED
    result = gather_sources(
        "Jade", mode=PUBLIC, scope=SearchScope.FICTION, page_id=None, embedder=embedder
    )
    assert len(result.sources) == 8
    assert [source.number for source in result.sources] == list(range(1, 9))
    assert {source.id for source in result.sources} <= {story.pk for story in stories}


@pytest.mark.django_db(transaction=True)
def test_retrieval_embeds_normalized_query_once_outside_read_transaction(tmp_path: Path) -> None:
    from apps.assistant.retrieval import gather_sources

    try:
        pages = scan(
            tmp_path,
            {
                "CORE/Key Hill.md": "body",
                "CORE/Other Hill.md": "# Sư phụ\nkey",
                "CORE/Third.md": "# Nghĩa\nno match",
                "DOCS/Fourth.md": "no match",
            },
        )
        for title, vector in (
            ("Key Hill", [0.0, 1.0]),
            ("Other Hill", [0.0, 1.0]),
            ("Third", [1.0, 0.0]),
            ("Fourth", [1.0, 0.0]),
        ):
            Chunk.objects.filter(page_id=pages[title].pk).update(
                vector=pack(vector), vector_model="bge-m3"
            )

        class Embedder:
            calls = 0

            def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
                self.calls += 1
                assert texts == ["key"]
                assert timeout == 120
                assert not connection.in_atomic_block
                return [[1.0, 0.0]]

        embedder = Embedder()
        result = gather_sources(
            "KEY?", mode=PUBLIC, scope=SearchScope.ALL, page_id=None, embedder=embedder
        )
        assert embedder.calls == 1
        assert [source.title for source in result.sources] == ["Key Hill", "Other Hill", "Third"]
        assert result.words_only is None
    finally:
        index_source("ideaverse", [])


def test_tags_use_whole_words_and_and_filter_for_entries_only(tmp_path: Path) -> None:
    from apps.assistant.retrieval import gather_sources

    pages = scan(tmp_path, {"CORE/Jade.md": "Jade, 1v1, Cổ Trang."})
    group = services.create_group(mode=PRIVATE, name="Synthetic filters")
    tags = {
        name: services.create_tag(group.pk, mode=PRIVATE, name=name)
        for name in ("HE", "X", "CANARY-PRIVATE secret")
    }
    good = entry(STORY, "Jade good", review="Jade")
    partial = entry(FILM, "Jade partial")
    hidden = entry(STORY, "CANARY-PRIVATE Jade", nsfw=True)
    first, second = [Tag.objects.get(name=name) for name in ("1v1", "Cổ Trang")]
    for row, chosen in (
        (good, [first, second]),
        (partial, [first]),
        (hidden, [tags["CANARY-PRIVATE secret"]]),
    ):
        for tag in chosen:
            services.tag_entry(row.pk, tag.pk, mode=PRIVATE, now=NOW)

    result = gather_sources(
        "Jade hè, cổ trang, 1v1, X, CANARY-PRIVATE secret",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
    )
    assert result.tags == ("Cổ Trang", "1v1")
    assert {source.id for source in result.sources} == {good.pk, pages["Jade"].pk}


def test_same_named_tags_in_separate_groups_are_alternatives_for_one_name() -> None:
    from apps.assistant.retrieval import gather_sources

    unused = Tag.objects.get(name="HE")  # seeded, on no entry: a tag of that name like any other
    first = services.create_group(mode=PRIVATE, name="Synthetic group one", position=100)
    second = services.create_group(mode=PRIVATE, name="Synthetic group two", position=101)
    hidden_group = services.create_group(mode=PRIVATE, name="Synthetic group three", position=99)
    he_first = services.create_tag(first.pk, mode=PRIVATE, name="HE")
    he_second = services.create_tag(second.pk, mode=PRIVATE, name="He")
    he_hidden = services.create_tag(hidden_group.pk, mode=PRIVATE, name="He")
    period = Tag.objects.get(name="Cổ Trang")
    one = entry(STORY, "Quartz one")
    two = entry(STORY, "Quartz two")
    partial = entry(STORY, "Quartz partial")
    hidden = entry(STORY, "Quartz CANARY-PRIVATE", nsfw=True)
    for row, tags in (
        (one, (he_first, period)),
        (two, (he_second, period)),
        (partial, (he_second,)),
        (hidden, (he_hidden, period)),
    ):
        for tag in tags:
            services.tag_entry(row.pk, tag.pk, mode=PRIVATE, now=NOW)

    result = gather_sources(
        "Quartz cổ trang HE",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
    )

    assert result.tags == ("Cổ Trang", "HE")
    assert {source.id for source in result.sources} == {one.pk, two.pk}
    assert result.tag_ids == {unused.pk, he_first.pk, he_second.pk, period.pk}


def test_page_reserves_two_section_chunks_then_five_page_chunks_and_related(tmp_path: Path) -> None:
    from apps.assistant.retrieval import gather_sources

    paragraphs = "\n\n".join(["Jade " + "stone " * 175] * 5)
    files = {
        "REFERENCE/Jade.md": "[[Neighbor]] [[Excluded]]\n"
        + "\n".join(f"# Topic {n}\nJade record" for n in range(7)),
        "CORE/Cốt Truyện/Two.md": chapter(2, f"# Gặp gỡ\n[[Jade]]\n\n{paragraphs}"),
        "CORE/Cốt Truyện/Four.md": chapter(4, "# Later\n[[Jade|Someone]]"),
        "CORE/Neighbor.md": "Jade related",
        "DOCS/Excluded.md": "Jade related outside RAG scope",
    }
    pages = scan(tmp_path, files)
    result = gather_sources(
        "Jade Cổ Trang",
        mode=PUBLIC,
        scope=SearchScope.FICTION,
        page_id=pages["Jade"].pk,
        embedder=UnconfiguredEmbedder(),
    )
    sources = result.sources
    assert [source.id for source in sources] == (
        [pages["Two"].pk] * 2 + [pages["Jade"].pk] * 5 + [pages["Neighbor"].pk]
    )
    assert [source.heading for source in sources[:2]] == [1, 1]
    assert all(source.canon == "not_canon" for source in sources[2:7])
    assert result.tags == ()
    assert result.facts == (
        "Jade xuất hiện lần đầu trong Cốt Truyện ở Chương 2, mục “Gặp gỡ” [1].",
        "Có trong 2 chương: Chương 2, Chương 4.",
        "Trang liên quan một bước: Four, Two, Neighbor.",
    )


@pytest.mark.parametrize("chapters_exist", [True, False])
def test_lookup_facts_when_page_has_no_appearances(tmp_path: Path, chapters_exist: bool) -> None:
    from apps.assistant.retrieval import gather_sources

    files = {"CORE/Jade.md": "Jade, introductory text"}
    if chapters_exist:
        files["CORE/Cốt Truyện/One.md"] = chapter(1, "Nobody appeared here.")
    pages = scan(tmp_path, files)
    result = gather_sources(
        "Ai vậy?",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=pages["Jade"].pk,
        embedder=UnconfiguredEmbedder(),
    )
    assert [source.id for source in result.sources] == [pages["Jade"].pk]
    assert result.facts == (
        (
            "Chưa thấy Jade trong chương nào."
            if chapters_exist
            else "Cốt Truyện chưa có chương nào, nên chưa biết Jade xuất hiện lần đầu ở chương nào."
        ),
    )


@pytest.mark.parametrize(
    ("mode", "sensitivity", "nsfw"),
    list(
        product(
            (PUBLIC, PRIVATE, "invalid"),
            (Sensitivity.PUBLIC, Sensitivity.PRIVATE, "UNKNOWN"),
            (False, True),
        )
    ),
)
def test_answer_sources_require_both_chunk_and_entry_visibility(
    mode: PrivacyMode,
    sensitivity: Sensitivity,
    nsfw: bool,
) -> None:
    from apps.assistant.retrieval import gather_sources

    story = entry(STORY, "CANARY-PRIVATE marker", nsfw=nsfw, review="marker")
    Chunk.objects.filter(page_id=story.pk).update(sensitivity=sensitivity)
    found = gather_sources(
        "marker", mode=mode, scope=SearchScope.ALL, page_id=None, embedder=UnconfiguredEmbedder()
    )
    assert bool(found.sources) == (
        mode is PRIVATE or (not nsfw and sensitivity == Sensitivity.PUBLIC)
    )


def test_page_that_disappears_before_retrieval_yields_no_sources() -> None:
    from apps.assistant.retrieval import gather_sources

    result = gather_sources(
        "Jade",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=new_id(),
        embedder=UnconfiguredEmbedder(),
    )
    assert not result.sources
    assert not result.facts


def test_lookup_facts_cover_possible_appearances_and_track_them_as_dependencies(
    tmp_path: Path,
) -> None:
    from apps.assistant.retrieval import context_visible, gather_sources

    scan(
        tmp_path,
        {
            "CORE/North/Star.md": "North star bio",
            "CORE/South/Star.md": "South star bio",
            "CORE/Lonely.md": "Lonely bio",
            "CORE/Cốt Truyện/Ch1.md": chapter(1, "[[Star]] arrives."),
            "CORE/Cốt Truyện/Ch4.md": chapter(4, "# Peak\n[[North/Star|Northern]] speaks."),
        },
    )
    north = Page.objects.get(path="CORE/North/Star.md")
    south = Page.objects.get(path="CORE/South/Star.md")
    lonely = Page.objects.get(path="CORE/Lonely.md")
    ch1 = Page.objects.get(path="CORE/Cốt Truyện/Ch1.md")

    north_gathered = gather_sources(
        "Khi nào xuất hiện?",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=north.pk,
        embedder=UnconfiguredEmbedder(),
    )
    assert north_gathered.facts == (
        "Star xuất hiện lần đầu trong Cốt Truyện ở Chương 4, mục “Peak” [1].",
        "Có trong 1 chương: Chương 4.",
        "Có thể Star có trong 1 chương khác, chưa chắc vì tên này có ở nhiều trang: Chương 1.",
        "Trang liên quan một bước: Ch1, Ch4.",
    )
    assert ch1.pk in north_gathered.fact_pages

    south_gathered = gather_sources(
        "Khi nào xuất hiện?",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=south.pk,
        embedder=UnconfiguredEmbedder(),
    )
    assert south_gathered.facts == (
        "Có thể Star có trong 1 chương khác, chưa chắc vì tên này có ở nhiều trang: Chương 1.",
    )
    assert ch1.pk in south_gathered.fact_pages

    lonely_gathered = gather_sources(
        "Khi nào xuất hiện?",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=lonely.pk,
        embedder=UnconfiguredEmbedder(),
    )
    assert lonely_gathered.facts == ("Chưa thấy Lonely trong chương nào.",)

    # Hiding a page that only appeared in `possible` must invalidate the answer in PUBLIC mode.
    assert context_visible(
        south_gathered.sources,
        mode=PUBLIC,
        page_ids=south_gathered.fact_pages,
        tag_ids=south_gathered.tag_ids,
        revisions=south_gathered.revisions,
    )
    Page.objects.filter(pk=ch1.pk).update(source="unknown-source")
    assert not context_visible(
        south_gathered.sources,
        mode=PUBLIC,
        page_ids=south_gathered.fact_pages,
        tag_ids=south_gathered.tag_ids,
        revisions=south_gathered.revisions,
    )


def test_gather_sources_excludes_dropped_chunks_from_sources_and_revisions(tmp_path: Path) -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, prompt_weight
    from apps.assistant.retrieval import context_visible, gather_sources

    heavy = "Jade " + "中" * 1400
    pages = scan(
        tmp_path,
        {
            "CORE/One.md": heavy,
            "CORE/Two.md": heavy,
            "CORE/Three.md": heavy,
            "CORE/Four.md": heavy,
        },
    )

    result = gather_sources(
        "Jade",
        mode=PUBLIC,
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
    )

    assert len(result.sources) == 2
    assert [source.number for source in result.sources] == [1, 2]
    assert (
        prompt_weight(build_messages("Jade", result.sources, result.facts)[1].content)
        <= MAX_PROMPT_WEIGHT
    )
    kept_ids = {source.id for source in result.sources}
    dropped_ids = {page.pk for page in pages.values()} - kept_ids
    assert len(dropped_ids) == 2
    kept_chunk_pks = set(Chunk.objects.filter(page_id__in=kept_ids).values_list("pk", flat=True))
    dropped_chunk_pks = set(
        Chunk.objects.filter(page_id__in=dropped_ids).values_list("pk", flat=True)
    )
    revision_pks = {pk for pk, _ in result.revisions}
    assert revision_pks == kept_chunk_pks
    assert revision_pks.isdisjoint(dropped_chunk_pks)

    dropped_title = next(title for title, page in pages.items() if page.pk in dropped_ids)
    scan(tmp_path, {f"CORE/{dropped_title}.md": "Jade updated"})
    assert context_visible(
        result.sources,
        mode=PUBLIC,
        page_ids=result.fact_pages,
        tag_ids=result.tag_ids,
        revisions=result.revisions,
    )

    kept_title = next(title for title, page in pages.items() if page.pk in kept_ids)
    scan(tmp_path, {f"CORE/{kept_title}.md": "Jade updated"})
    assert not context_visible(
        result.sources,
        mode=PUBLIC,
        page_ids=result.fact_pages,
        tag_ids=result.tag_ids,
        revisions=result.revisions,
    )


def test_gather_sources_for_page_counts_page_title_and_facts_when_fitting(tmp_path: Path) -> None:
    from apps.assistant.prompts import MAX_PROMPT_WEIGHT, build_messages, prompt_weight
    from apps.assistant.retrieval import gather_sources

    heavy = "中" * 1400
    pages = scan(
        tmp_path,
        {
            "CORE/Mây.md": "\n".join(f"# Mục {n}\n{heavy}" for n in range(1, 5)),
        },
    )

    result = gather_sources(
        "Ai vậy?",
        mode=PUBLIC,
        scope=SearchScope.ALL,
        page_id=pages["Mây"].pk,
        embedder=UnconfiguredEmbedder(),
    )

    assert len(result.sources) == 2
    assert [source.number for source in result.sources] == [1, 2]
    assert len(result.revisions) == 2
    assert (
        prompt_weight(
            build_messages("Ai vậy?", result.sources, result.facts, page_title="Mây")[1].content
        )
        <= MAX_PROMPT_WEIGHT
    )
