"""Split a page into bounded pieces at the nearest preferred text boundary."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from shared.markdown import Section

MAX_CHUNK = 1500
PATH_SEPARATOR = " \u203a "


@dataclass(frozen=True)
class ChunkText:
    order: int
    heading: int | None
    path: tuple[str, ...]
    body: str


def _pieces(text: str) -> Iterator[str]:
    start = 0
    while len(text) - start > MAX_CHUNK:
        end = start + MAX_CHUNK
        for separator in ("\n\n", "\n", " "):
            cut = text.rfind(separator, start + 1, end + len(separator))
            if cut != -1:
                yield text[start:cut]
                start = cut + len(separator)
                break
        else:
            yield text[start:end]
            start = end
    if start < len(text):
        yield text[start:]


def chunk_page(title: str, sections: Sequence[Section]) -> list[ChunkText]:
    chunks = [
        ChunkText(order, section.heading, section.path, body)
        for order, (section, body) in enumerate(
            ((section, body) for section in sections for body in _pieces(section.text)), 1
        )
    ]
    return chunks or [ChunkText(1, None, (), "")]


def embed_text(title: str, path: str, body: str) -> str:
    location = f"{title}{PATH_SEPARATOR}{path}" if path else title
    return f"{location}\n\n{body}"
