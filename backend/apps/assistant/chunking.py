"""Split a page into bounded pieces at the nearest preferred text boundary."""

from collections.abc import Iterator, Sequence
from dataclasses import dataclass

from apps.assistant.entry_sources import EntryText
from apps.vault.index_hooks import IndexedEntry
from shared.markdown import Section
from shared.text import clean_multiline

MAX_CHUNK = 1500
PATH_SEPARATOR = " \u203a "
QWEN_QUERY_PREFIX = (
    "Instruct: Given a question or search words, retrieve note passages that answer or match them"
    "\nQuery:"
)


def query_text(query: str, *, model: str) -> str:
    return QWEN_QUERY_PREFIX + query if model.startswith("qwen3-embedding") else query


@dataclass(frozen=True)
class ChunkText:
    order: int
    heading: int | None
    path: tuple[str, ...]
    body: str


def _clean_section(text: str) -> str:
    return "\n".join(line.rstrip() for line in clean_multiline(text).split("\n"))


def entry_sections(entry: IndexedEntry, kind_label: str, text: EntryText) -> tuple[Section, ...]:
    lines = (
        ("Loại mục", kind_label),
        ("Tên khác", ", ".join(entry.other_names)),
        ("Tag", ", ".join(entry.tags)),
        *text.lines,
    )
    sections = [
        Section(None, (), "\n".join(f"{label}: {value}" for label, value in lines if value))
    ]
    if review := _clean_section(text.review):
        sections.append(Section(None, ("Nhận xét",), review))
    for path, body in text.sections:
        if cleaned := _clean_section(body):
            sections.append(Section(None, path, cleaned))
    return tuple(sections)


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


def chunk_page(sections: Sequence[Section]) -> list[ChunkText]:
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
