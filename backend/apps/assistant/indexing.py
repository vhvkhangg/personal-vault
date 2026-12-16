"""Update derived chunks and their word rows inside the Reader scan."""

import logging
from collections import defaultdict
from collections.abc import Sequence
from hashlib import sha256
from itertools import batched
from time import perf_counter
from uuid import UUID

from django.db import transaction
from django.db.models import Max

from apps.assistant.adapters import delete_rows, write_rows
from apps.assistant.chunking import PATH_SEPARATOR, chunk_page, embed_text
from apps.assistant.models import Chunk
from apps.assistant.vectors import start_vectors
from apps.reader.scan_hooks import ScannedText
from apps.reader.sources import sensitivity_of
from shared.markdown import page_sections
from shared.privacy import Sensitivity

_LOG = logging.getLogger(__name__)


def _drop(chunks: Sequence[Chunk]) -> None:
    delete_rows(chunk.number for chunk in chunks)
    for ids in batched((chunk.pk for chunk in chunks), 500, strict=False):
        Chunk.objects.filter(pk__in=ids).delete()


def _save_page(
    source: str, page: ScannedText, old: list[Chunk], sensitivity: Sensitivity, number: int
) -> tuple[int, int, int]:
    public = sensitivity is Sensitivity.PUBLIC
    if page.text is None:
        updated = 0
        for existing in old:
            if existing.sensitivity != sensitivity:
                existing.sensitivity = sensitivity
                existing.save(update_fields=("sensitivity",))
                write_rows(existing, public=public)
                updated += 1
        return number, updated, 0

    by_order = {chunk.order: chunk for chunk in old}
    vectors = {
        chunk.sha256: (chunk.vector, chunk.vector_model)
        for chunk in old
        if chunk.vector is not None
    }
    updated = 0
    for part in chunk_page(page.title, page_sections(page.text)):
        path = PATH_SEPARATOR.join(part.path)
        digest = sha256(embed_text(page.title, part.path, part.body).encode("utf-8")).hexdigest()
        desired = (page.title, part.heading, path, part.body, digest, sensitivity)
        chunk: Chunk | None = by_order.pop(part.order, None)
        if chunk is None:
            number += 1
            chunk = Chunk(source=source, page_id=page.page_id, order=part.order, number=number)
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
        write_rows(chunk, public=public)
        updated += 1
    _drop(list(by_order.values()))
    return number, updated, len(by_order)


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
