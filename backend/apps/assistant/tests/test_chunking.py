import pytest

from apps.assistant import chunking
from shared.markdown import Section


@pytest.mark.parametrize("separator", ["\n\n", "\n", " ", ""])
def test_chunks_split_at_preferred_boundary_without_losing_text(separator: str) -> None:

    first = "a" * (1500 - len(separator))
    second = "b" * 100
    chunks = chunking.chunk_page("Title", (Section(3, ("Top", "Sub"), first + separator + second),))

    assert [(c.order, c.heading, c.path, c.body) for c in chunks] == [
        (1, 3, ("Top", "Sub"), first),
        (2, 3, ("Top", "Sub"), second),
    ]
    assert all(len(c.body) <= 1500 for c in chunks)


def test_chunking_keeps_sections_and_prioritizes_blank_lines() -> None:

    text = "a" * 900 + "\n\n" + "b" * 200 + "\n" + "c" * 700
    chunks = chunking.chunk_page(
        "Page",
        (
            Section(None, (), "Intro"),
            Section(1, ("Empty",), ""),
            Section(2, ("Top",), text),
        ),
    )
    assert [(c.order, c.heading, c.body) for c in chunks] == [
        (1, None, "Intro"),
        (2, 2, "a" * 900),
        (3, 2, text[902:]),
    ]


def test_title_only_chunk_and_embedding_format() -> None:
    [chunk] = chunking.chunk_page("Only title", ())

    assert (chunk.order, chunk.heading, chunk.path, chunk.body) == (1, None, (), "")
    assert chunking.embed_text("Only title", "", "") == "Only title\n\n"
    assert (
        chunking.embed_text("Title", "Top \u203a Sub", "Body")
        == "Title \u203a Top \u203a Sub\n\nBody"
    )


def test_query_text_uses_the_model_specific_prefix() -> None:
    from apps.assistant.chunking import query_text

    assert query_text("Mây?", model="bge-m3") == "Mây?"
    assert query_text("Mây?", model="qwen3-embedding:0.6b") == (
        "Instruct: Given a question or search words, retrieve note passages "
        "that answer or match them\nQuery:Mây?"
    )
