from pathlib import Path
from unicodedata import normalize

import pytest
from django.conf import settings
from django.db import connection
from django.db.models import Max

from apps.assistant.adapters import UnconfiguredEmbedder, pack
from apps.assistant.indexing import index_source
from apps.assistant.models import Chunk
from apps.assistant.selectors import SearchScope, WordsOnly
from apps.assistant.tests.entries import FILM, NOW, PRIVATE, STORY, entry, leftover_chunk
from apps.film.models import FilmFormat, FilmStyle
from apps.film.services import create_film
from apps.reader.models import Page
from apps.reader.services import scan_source
from apps.reader.sources import Source as ReaderSource
from apps.vault import services
from apps.vault.models import NameLanguage, Tag
from shared.ids import new_id

pytestmark = pytest.mark.django_db


def scan(root: Path, files: dict[str, str], *, key: str = "ideaverse") -> dict[str, Page]:
    for path, text in files.items():
        file = root / path
        file.parent.mkdir(parents=True, exist_ok=True)
        file.write_text(text, encoding="utf-8")
    scan_source(ReaderSource(key, "Fixture", root), now=NOW)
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
    result = gather_sources("Jade", scope=SearchScope.PAGES, page_id=None, embedder=embedder)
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
    result = gather_sources("Jade", scope=SearchScope.FICTION, page_id=None, embedder=embedder)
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
        result = gather_sources("KEY?", scope=SearchScope.ALL, page_id=None, embedder=embedder)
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


@pytest.mark.parametrize("trashed", [False, True])
def test_a_leftover_chunk_of_a_hidden_entry_is_no_source(trashed: bool) -> None:
    from apps.assistant.retrieval import gather_sources

    shown = entry(STORY, "Shown marker")
    hidden = entry(STORY, "CANARY-PRIVATE marker", nsfw=not trashed)
    if trashed:
        services.trash_entry(hidden.pk, mode=PRIVATE, now=NOW)
    leftover_chunk(hidden, "CANARY-PRIVATE marker")
    found = gather_sources(
        "marker", scope=SearchScope.ALL, page_id=None, embedder=UnconfiguredEmbedder()
    )
    assert [source.id for source in found.sources] == [shown.pk]


def test_page_that_disappears_before_retrieval_yields_no_sources() -> None:
    from apps.assistant.retrieval import gather_sources

    result = gather_sources(
        "Jade",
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
        scope=SearchScope.ALL,
        page_id=lonely.pk,
        embedder=UnconfiguredEmbedder(),
    )
    assert lonely_gathered.facts == ("Chưa thấy Lonely trong chương nào.",)

    # Losing a page that only appeared in `possible` must invalidate the answer.
    assert context_visible(
        south_gathered.sources,
        page_ids=south_gathered.fact_pages,
        tag_ids=south_gathered.tag_ids,
        revisions=south_gathered.revisions,
    )
    Page.objects.filter(pk=ch1.pk).delete()
    assert not context_visible(
        south_gathered.sources,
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
        page_ids=result.fact_pages,
        tag_ids=result.tag_ids,
        revisions=result.revisions,
    )

    kept_title = next(title for title, page in pages.items() if page.pk in kept_ids)
    scan(tmp_path, {f"CORE/{kept_title}.md": "Jade updated"})
    assert not context_visible(
        result.sources,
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


def test_source_limits_text_lists_only_the_active_parts() -> None:
    from apps.assistant.retrieval import NO_LIMITS, SourceLimits

    assert NO_LIMITS.text == ""
    assert SourceLimits(only_canon=True).text == "Giới hạn: chỉ canon."
    assert (
        SourceLimits(must_have=("linh văn", "Bạch Lão")).text
        == "Giới hạn: phải có “linh văn”, “Bạch Lão”."
    )
    assert SourceLimits(must_not_have=("ngược",)).text == "Giới hạn: không có “ngược”."
    assert (
        SourceLimits(
            only_canon=True,
            must_have=("linh văn", "Bạch Lão"),
            must_not_have=("ngược",),
        ).text
        == "Giới hạn: chỉ canon; phải có “linh văn”, “Bạch Lão”; không có “ngược”."
    )


def test_only_canon_filters_ideas_and_sandbox_before_ranking(tmp_path: Path) -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    files = {
        "CORE/Canon Note.md": "Một ghi chú ngắn về Jade.",
        "IDEAS/Idea Note.md": "Jade idea",
        "SANDBOX/Sketch Note.md": "Jade sketch",
        **{f"IDEAS/Jade {n}.md": f"Jade Jade Jade {n}" for n in range(8)},
    }
    pages = scan(tmp_path, files)
    story = entry(STORY, "Truyện có Jade", review="Jade story")
    embedder = UnconfiguredEmbedder()

    unlimited = gather_sources("Jade", scope=SearchScope.ALL, page_id=None, embedder=embedder)
    assert any(source.canon == "not_canon" for source in unlimited.sources)

    canon_only = gather_sources(
        "Jade",
        scope=SearchScope.ALL,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(only_canon=True),
    )
    assert {source.id for source in canon_only.sources} == {pages["Canon Note"].pk, story.pk}
    assert all(source.canon == "canon" for source in canon_only.sources)


def test_only_canon_about_a_page_drops_non_canon_related_and_non_canon_page(
    tmp_path: Path,
) -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    pages = scan(
        tmp_path,
        {
            "CORE/Jade.md": "[[Canon Friend]] [[Draft Friend]]\nJade bio.",
            "CORE/Canon Friend.md": "Jade canon companion.",
            "IDEAS/Draft Friend.md": "Jade draft companion.",
            "DOCS/Guide.md": "Jade guide.",
            "CORE/Cốt Truyện/Two.md": chapter(2, "# Gặp gỡ\n[[Jade]] appears."),
        },
    )
    embedder = UnconfiguredEmbedder()
    canon_limit = SourceLimits(only_canon=True)

    result = gather_sources(
        "Jade",
        scope=SearchScope.ALL,
        page_id=pages["Jade"].pk,
        embedder=embedder,
        limits=canon_limit,
    )
    assert pages["Draft Friend"].pk not in {source.id for source in result.sources}
    assert pages["Draft Friend"].pk not in result.fact_pages
    assert pages["Canon Friend"].pk in {source.id for source in result.sources}
    assert result.sources[0].id == pages["Two"].pk
    assert result.facts == (
        "Jade xuất hiện lần đầu trong Cốt Truyện ở Chương 2, mục “Gặp gỡ” [1].",
        "Có trong 1 chương: Chương 2.",
        "Trang liên quan một bước: Canon Friend, Two.",
    )

    for excluded in ("Draft Friend", "Guide"):
        empty = gather_sources(
            "Jade",
            scope=SearchScope.ALL,
            page_id=pages[excluded].pk,
            embedder=embedder,
            limits=canon_limit,
        )
        assert not empty.sources
        assert not empty.facts
        assert not empty.fact_pages


@pytest.mark.parametrize(
    ("phrase", "title", "body", "found"),
    [
        ("linh văn", "Note", "Quartz Linh văn cổ", True),
        ("linh văn", "Note", "Quartz LINH-VĂN", True),
        ("linh văn", "Note", "Quartz linh\nvăn", True),
        ("linh văn", "Note", normalize("NFD", "Quartz linh văn cổ"), True),
        ("linh văn", "Note", "Quartz linh hồn", False),
        ("linh văn", "Note", "Quartz văn linh", False),
        ("linh văn", "Note", "Quartz linh vănn", False),
        ("linh van", "Note", "Quartz linh văn", False),
        ("HE", "Note", "Quartz she", False),
        ("灵文", "Note", "Quartz 这是灵文古书", True),
        ("linh văn", "Quartz Linh", "văn cổ", False),
    ],
)
def test_word_matching_table(
    tmp_path: Path, phrase: str, title: str, body: str, found: bool
) -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    pages = scan(tmp_path, {f"CORE/{title}.md": body})
    # Write the raw text directly on the chunk so decomposed (NFD) input stays NFD in SQLite.
    Chunk.objects.filter(page_id=pages[title].pk).update(body=body)
    result = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
        limits=SourceLimits(must_have=(phrase,)),
    )
    assert ([source.id for source in result.sources] == [pages[title].pk]) is found


def test_word_limits_judge_pages_and_entries_as_a_whole(tmp_path: Path) -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    # Long section whose split cuts right between "linh" and "văn" across two chunks,
    # and a CJK section over 1,500 chars with no spaces whose hard cut splits "灵文".
    filler = ("x " * 744).strip()
    split_body = f"Quartz {filler} linh văn tail"
    cjk_body = "甲" * 1499 + "灵文"
    pages = scan(
        tmp_path,
        {
            "CORE/Whole.md": "# Mot\nalpha\n# Hai\nbeta\n# Ba\nQuartz target",
            "CORE/Partial.md": "# Mot\nalpha\n# Hai\nQuartz target",
            "CORE/Bí Mật.md": "Quartz in title-banned page",
            "CORE/HeadingBanned.md": "# Bí Mật\nQuartz in heading-banned page",
            "CORE/EmptyChunkBanned.md": "Quartz in empty-chunk-banned page",
            "CORE/LongSplit.md": split_body,
            "CORE/Quartz CJK.md": cjk_body,
            "CORE/Quartz TwoSections.md": "# A\n这是心灵\n# B\n文字说明",
        },
    )
    # Plant a chunk with an empty body whose path carries the must-not word.
    empty_page = pages["EmptyChunkBanned"]
    last = Chunk.objects.aggregate(number=Max("number"), order=Max("order"))
    Chunk.objects.create(
        source="ideaverse",
        page_id=empty_page.pk,
        number=(last["number"] or 0) + 1,
        order=(last["order"] or 0) + 1,
        title=empty_page.title,
        path="Bí Mật",
        body="",
        sha256="0" * 64,
    )
    split_chunks = list(Chunk.objects.filter(page_id=pages["LongSplit"].pk).order_by("order"))
    assert len(split_chunks) == 2
    assert split_chunks[0].body.endswith("linh")
    assert split_chunks[1].body.startswith("văn")
    cjk_chunks = list(Chunk.objects.filter(page_id=pages["Quartz CJK"].pk).order_by("order"))
    assert len(cjk_chunks) == 2
    assert cjk_chunks[0].body.endswith("灵")
    assert cjk_chunks[1].body == "文"

    story = entry(STORY, "Truyện thử", review="Quartz review without tag word")
    group = services.create_group(mode=PRIVATE, name="Synthetic limits")
    nguoc = services.create_tag(group.pk, mode=PRIVATE, name="Ngược")
    services.tag_entry(story.pk, nguoc.pk, mode=PRIVATE, now=NOW)
    clean_story = entry(STORY, "Truyện vui", review="Quartz happy review")
    film = create_film(
        mode=PRIVATE,
        now=NOW,
        names=[services.NewName("Mùa Thu", NameLanguage.VI)],
        format=FilmFormat.OTHER,
        style=FilmStyle.ANIMATION,
        work=services.WorkData(review="Quartz neutral review"),
    )
    embedder = UnconfiguredEmbedder()

    # Both must-have words in different sections keep the page and let its other chunk rank.
    both = gather_sources(
        "Quartz target",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_have=("alpha", "beta")),
    )
    assert [source.id for source in both.sources] == [pages["Whole"].pk]
    assert both.sources[0].path == "Ba"

    # Must-not in one section drops every chunk of that page.
    no_beta = gather_sources(
        "Quartz target",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_have=("alpha",), must_not_have=("beta",)),
    )
    assert [source.id for source in no_beta.sources] == [pages["Partial"].pk]

    # Story tagged Ngược is excluded whole even though its Nhận xét lacks the word.
    no_nguoc = gather_sources(
        "Quartz",
        scope=SearchScope.FICTION,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_not_have=("ngược",)),
    )
    assert {source.id for source in no_nguoc.sources} == {clean_story.pk}

    # Entry label "Phim" leaves out every film (name, format and review do not contain it).
    with_film = gather_sources(
        "Quartz neutral",
        scope=SearchScope.ALL,
        page_id=None,
        embedder=embedder,
    )
    assert film.pk in {source.id for source in with_film.sources}
    no_film = gather_sources(
        "Quartz neutral",
        scope=SearchScope.ALL,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_not_have=("Phim",)),
    )
    assert film.pk not in {source.id for source in no_film.sources}

    # Must-not only in title, only in heading, or only in an empty-body chunk leaves the page out.
    no_secret = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_not_have=("bí mật",)),
    )
    found_ids = {source.id for source in no_secret.sources}
    for banned in ("Bí Mật", "HeadingBanned", "EmptyChunkBanned"):
        assert pages[banned].pk not in found_ids

    # A phrase cut between two chunks of a long section is found for both kinds of limit.
    kept_split = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_have=("linh văn",)),
    )
    assert {source.id for source in kept_split.sources} == {pages["LongSplit"].pk}
    dropped_split = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_not_have=("linh văn",)),
    )
    assert pages["LongSplit"].pk not in {source.id for source in dropped_split.sources}

    # A CJK phrase cut hard across two 1,500-character chunks is found for both kinds of limit.
    kept_cjk = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_have=("灵文",)),
    )
    assert {source.id for source in kept_cjk.sources} == {pages["Quartz CJK"].pk}
    dropped_cjk = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=embedder,
        limits=SourceLimits(must_not_have=("灵文",)),
    )
    assert pages["Quartz CJK"].pk not in {source.id for source in dropped_cjk.sources}

    # Two separate CJK sections must not glue across the section break.
    assert pages["Quartz TwoSections"].pk not in {source.id for source in kept_cjk.sources}
    assert pages["Quartz TwoSections"].pk in {source.id for source in dropped_cjk.sources}


def test_limits_combine_with_scope_and_tags(tmp_path: Path) -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    pages = scan(
        tmp_path,
        {
            "CORE/Canon.md": "Quartz Cổ Trang keep",
            "IDEAS/Draft.md": "Quartz Cổ Trang keep",
        },
    )
    good_story = entry(STORY, "Quartz Story", review="keep")
    other_story = entry(STORY, "Quartz Story Two", review="drop")
    entry(STORY, "Quartz Story Three", review="keep")
    period = Tag.objects.get(name="Cổ Trang")
    for row in (good_story, other_story):
        services.tag_entry(row.pk, period.pk, mode=PRIVATE, now=NOW)

    all_scope = gather_sources(
        "Quartz Cổ Trang",
        scope=SearchScope.ALL,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
        limits=SourceLimits(only_canon=True, must_have=("keep",)),
    )
    assert all_scope.tags == ("Cổ Trang",)
    assert {source.id for source in all_scope.sources} == {pages["Canon"].pk, good_story.pk}

    stories_only = gather_sources(
        "Quartz Cổ Trang",
        scope=SearchScope.FICTION,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
        limits=SourceLimits(only_canon=True, must_have=("keep",)),
    )
    assert stories_only.tags == ("Cổ Trang",)
    assert {source.id for source in stories_only.sources} == {good_story.pk}


@pytest.mark.django_db(transaction=True)
def test_limits_embed_once_outside_transaction_and_recheck_must_not(tmp_path: Path) -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    try:
        pages = scan(
            tmp_path,
            {
                "CORE/Changes.md": "Quartz keep",
                "CORE/Stays.md": "Quartz keep",
            },
        )
        Chunk.objects.filter(page_id__in=[page.pk for page in pages.values()]).update(
            vector=pack([1.0, 0.0]), vector_model="bge-m3"
        )

        class Embedder:
            calls = 0

            def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
                self.calls += 1
                assert not connection.in_atomic_block
                # While Ollama embeds the question, Changes gains the must-not word.
                scan(tmp_path, {"CORE/Changes.md": "Quartz keep forbidden"})
                Chunk.objects.filter(page_id=pages["Changes"].pk).update(
                    vector=pack([1.0, 0.0]), vector_model="bge-m3"
                )
                return [[1.0, 0.0]]

        embedder = Embedder()
        result = gather_sources(
            "Quartz",
            scope=SearchScope.PAGES,
            page_id=None,
            embedder=embedder,
            limits=SourceLimits(only_canon=True, must_have=("keep",), must_not_have=("forbidden",)),
        )
        assert embedder.calls == 1
        assert {source.id for source in result.sources} == {pages["Stays"].pk}
        assert result.words_only is None
    finally:
        index_source("ideaverse", [])


def test_must_have_word_only_on_nsfw_entry_matches_unknown_word() -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    entry(STORY, "Quartz shown", review="Plain text")
    hidden = entry(STORY, "Quartz CANARY-PRIVATE", review="secretword", nsfw=True)
    leftover_chunk(hidden, "Quartz secretword CANARY-PRIVATE", vector=[1.0, 0.0])

    class FailingEmbedder:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            pytest.fail("Hidden vectors must not trigger embedding")

    from_nsfw = gather_sources(
        "Quartz",
        scope=SearchScope.ALL,
        page_id=None,
        embedder=FailingEmbedder(),
        limits=SourceLimits(must_have=("secretword",)),
    )
    from_nobody = gather_sources(
        "Quartz",
        scope=SearchScope.ALL,
        page_id=None,
        embedder=FailingEmbedder(),
        limits=SourceLimits(must_have=("nobodyhasthis",)),
    )
    assert from_nsfw == from_nobody
    assert not from_nsfw.sources


def test_empty_candidates_after_limits_clear_words_only_and_skip_embedding(
    tmp_path: Path,
) -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    pages = scan(
        tmp_path / "mixed",
        {
            "CORE/WithVector.md": "Quartz canon text.",
            "CORE/NoVector.md": "Quartz unembedded text.",
            "IDEAS/IdeaWithVector.md": "Quartz idea text.",
        },
    )
    Chunk.objects.filter(page_id__in=[pages["WithVector"].pk, pages["IdeaWithVector"].pk]).update(
        vector=pack([1.0, 0.0]), vector_model=settings.EMBED_MODEL
    )

    class FailingEmbedder:
        def embed(self, texts: list[str], *, timeout: float) -> list[list[float]]:
            pytest.fail("Embedder must not be called when limits leave no candidates")

    # Word limit leaves no candidate: embedder is not called and words_only is None.
    no_match = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=FailingEmbedder(),
        limits=SourceLimits(must_have=("nobodyhasthis",)),
    )
    assert not no_match.sources
    assert no_match.words_only is None

    # A page without a vector that passes the limits still reports NO_VECTORS.
    without_vector = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=FailingEmbedder(),
        limits=SourceLimits(must_have=("unembedded",)),
    )
    assert [source.id for source in without_vector.sources] == [pages["NoVector"].pk]
    assert without_vector.words_only is WordsOnly.NO_VECTORS

    # With only an IDEAS/ page that has a vector, only_canon skips embedding and clears words_only.
    ideas_only = scan(tmp_path / "ideas_only", {"IDEAS/IdeaWithVector.md": "Quartz idea text."})
    Chunk.objects.filter(page_id=ideas_only["IdeaWithVector"].pk).update(
        vector=pack([1.0, 0.0]), vector_model=settings.EMBED_MODEL
    )
    canon_empty = gather_sources(
        "Quartz",
        scope=SearchScope.PAGES,
        page_id=None,
        embedder=FailingEmbedder(),
        limits=SourceLimits(only_canon=True),
    )
    assert not canon_empty.sources
    assert canon_empty.words_only is None
    assert canon_empty.revisions == frozenset()


def test_no_hits_with_remaining_candidate_keeps_one_evidence_revision() -> None:
    from apps.assistant.retrieval import SourceLimits, gather_sources

    story = entry(STORY, "Mùa Đông", review="Nội dung chứa từđặcbiệt.")
    first_chunk = Chunk.objects.filter(page_id=story.pk).order_by("number").first()
    assert first_chunk is not None

    with_evidence = gather_sources(
        "KhôngKhớpCâuHỏi",
        scope=SearchScope.FICTION,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
        limits=SourceLimits(must_have=("từđặcbiệt",)),
    )
    assert with_evidence.sources == ()
    assert with_evidence.words_only is WordsOnly.NOT_CONFIGURED
    assert with_evidence.revisions == frozenset({(first_chunk.pk, first_chunk.sha256)})

    nothing_left = gather_sources(
        "KhôngKhớpCâuHỏi",
        scope=SearchScope.FICTION,
        page_id=None,
        embedder=UnconfiguredEmbedder(),
        limits=SourceLimits(must_have=("khôngcóởđâu",)),
    )
    assert nothing_left.sources == ()
    assert nothing_left.words_only is None
    assert nothing_left.revisions == frozenset()
