"""Update derived chunks and their word rows inside the source write."""

import logging
from collections import defaultdict
from collections.abc import Sequence
from hashlib import sha256
from itertools import batched
from time import perf_counter
from uuid import UUID

from django.db import transaction
from django.db.models import Max

from apps.assistant.adapters import write_rows
from apps.assistant.chunking import PATH_SEPARATOR, chunk_page, embed_text, entry_sections
from apps.assistant.entry_sources import source_for
from apps.assistant.models import Chunk
from apps.assistant.vectors import start_vectors
from apps.reader.scan_hooks import ScannedText
from apps.reader.sources import sensitivity_of
from apps.vault.index_hooks import IndexedEntry
from apps.vault.selectors import kind_label
from shared.markdown import Section, page_sections
from shared.privacy import Sensitivity

_LOG = logging.getLogger(__name__)


def _drop(chunks: Sequence[Chunk]) -> None:
    for ids in batched((chunk.pk for chunk in chunks), 500, strict=False):
        Chunk.objects.filter(pk__in=ids).delete()


def _save_page(
    source: str, page: ScannedText, old: list[Chunk], sensitivity: Sensitivity, number: int
) -> tuple[int, int, int]:
    if page.text is not None:
        return _save_sections(
            source,
            page.page_id,
            title=page.title,
            sections=page_sections(page.text),
            old=old,
            sensitivity=sensitivity,
            number=number,
        )
    updated = 0
    for existing in old:
        if existing.sensitivity != sensitivity:
            existing.sensitivity = sensitivity
            existing.save(update_fields=("sensitivity",))
            write_rows(existing, public=sensitivity is Sensitivity.PUBLIC)
            updated += 1
    return number, updated, 0


def _save_sections(
    source: str,
    page_id: UUID,
    *,
    title: str,
    sections: Sequence[Section],
    old: list[Chunk],
    sensitivity: Sensitivity,
    number: int,
) -> tuple[int, int, int]:
    by_order = {chunk.order: chunk for chunk in old}
    vectors = {
        chunk.sha256: (chunk.vector, chunk.vector_model)
        for chunk in old
        if chunk.vector is not None
    }
    updated = 0
    for part in chunk_page(sections):
        path = PATH_SEPARATOR.join(part.path)
        digest = sha256(embed_text(title, path, part.body).encode("utf-8")).hexdigest()
        desired = (title, part.heading, path, part.body, digest, sensitivity)
        chunk: Chunk | None = by_order.pop(part.order, None)
        if chunk is None:
            number += 1
            chunk = Chunk(source=source, page_id=page_id, order=part.order, number=number)
        elif desired == (
            chunk.title,
            chunk.heading,
            chunk.path,
            chunk.body,
            chunk.sha256,
            chunk.sensitivity,
        ):
            continue
        chunk.title, chunk.heading, chunk.path, chunk.body, chunk.sha256, chunk.sensitivity = (
            desired
        )
        chunk.vector, chunk.vector_model = vectors.get(digest, (None, ""))
        chunk.save()
        write_rows(chunk, public=sensitivity is Sensitivity.PUBLIC)
        updated += 1
    _drop(list(by_order.values()))
    return number, updated, len(by_order)


def index_entry_chunks(entry: IndexedEntry) -> None:
    source = source_for(entry.kind)
    if source is None:
        return
    old = list(Chunk.objects.filter(source=entry.kind, page_id=entry.id).order_by("order"))
    text = source(entry.id) if entry.live else None
    if text is None:
        _drop(old)
        written, removed = 0, len(old)
    else:
        label = kind_label(entry.kind)
        _, written, removed = _save_sections(
            entry.kind,
            entry.id,
            title=entry.title or label,
            sections=entry_sections(entry, label, text),
            old=old,
            sensitivity=Sensitivity.PRIVATE if entry.nsfw else Sensitivity.PUBLIC,
            number=Chunk.objects.aggregate(last=Max("number"))["last"] or 0,
        )
        transaction.on_commit(start_vectors)
    if written or removed:
        _LOG.info(
            "Chunk index entry=%s kind=%s written=%d removed=%d",
            entry.id,
            entry.kind,
            written,
            removed,
        )


@transaction.atomic
def index_source(source_key: str, pages: Sequence[ScannedText]) -> None:
    started = perf_counter()
    sensitivity = sensitivity_of(source_key)
    old: dict[UUID, list[Chunk]] = defaultdict(list)
    for chunk in Chunk.objects.filter(source=source_key).order_by("order").iterator():
        old[chunk.page_id].append(chunk)
    number = Chunk.objects.aggregate(last=Max("number"))["last"] or 0
    written = removed = 0
    for page in pages:
        number, updated, dropped = _save_page(
            source_key, page, old.pop(page.page_id, []), sensitivity, number
        )
        written += updated
        removed += dropped
    for remaining in old.values():
        _drop(remaining)
        removed += len(remaining)
    transaction.on_commit(start_vectors)
    _LOG.info(
        "Chunk index source=%s written=%d removed=%d ms=%d",
        source_key,
        written,
        removed,
        round((perf_counter() - started) * 1000),
    )
