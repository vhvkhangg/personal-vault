"""Writes for work stages (`WorkArc`, docs/modules/work-parts.md → Rules → Stages).

Each stage is a synced record of its own (`insert_record`, `save_record`, `delete_record`):
editing one never stamps its work, and every write rebuilds the work's search document and
assistant chunks via `index_piece`.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from typing import Any
from uuid import UUID

from django.db import IntegrityError, transaction

from apps.vault.models import (
    ARC_NAME_MAX_LENGTH,
    ARC_NAME_MESSAGE,
    DUPLICATE_ARC_MESSAGE,
    Entry,
    WorkArc,
)
from apps.vault.selectors import (
    EntryNotFound,
    VaultError,
    arc_style_of,
    get_arc,
    get_entry,
    visible_children,
    work_model_of,
)
from apps.vault.services.core import normalized_if_valid
from apps.vault.services.outbox import delete_record, insert_record, save_record
from apps.vault.services.parts import index_piece
from shared.privacy import PrivacyMode
from shared.text import clean_multiline
from shared.work_place import (
    FILM_RANGE,
    STORY_RANGE,
    RangeEnd,
    RangeStyle,
    WorkRange,
    clean_work_range,
    read_range_ends,
)

ARC_FIELDS = frozenset({"name", "first", "last", "summary"})


class InvalidArc(VaultError, ValueError):
    """Base error for an invalid stage value or unknown key."""

    public_message = "Thông tin giai đoạn không hợp lệ."


class InvalidArcName(InvalidArc):
    """A stage name must have at least one letter or digit and at most 200 characters."""

    public_message = ARC_NAME_MESSAGE


class DuplicateArc(VaultError):
    """The work already has a stage with the same normalised name."""

    public_message = DUPLICATE_ARC_MESSAGE


class InvalidArcRange(InvalidArc):
    """Invalid stage range for a story."""

    public_message = STORY_RANGE.range_error


class InvalidFilmArcRange(InvalidArcRange):
    """Invalid stage range for a film."""

    public_message = FILM_RANGE.range_error


def _range_error_for(style: RangeStyle) -> type[InvalidArcRange]:
    return InvalidFilmArcRange if style.group_required else InvalidArcRange


def _work_entry(entry_id: UUID, *, mode: PrivacyMode) -> tuple[Entry, RangeStyle]:
    entry = get_entry(entry_id, mode=mode)
    if work_model_of(entry.kind) is None:
        raise EntryNotFound
    return entry, arc_style_of(entry.kind)


def clean_arc_name(value: object) -> tuple[str, str]:
    """Validate and normalise a stage name to one NFC line and its comparison key."""
    if not isinstance(value, str):
        raise InvalidArcName
    cleaned = " ".join(unicodedata.normalize("NFC", value).split())
    normalized = normalized_if_valid(cleaned, max_length=ARC_NAME_MAX_LENGTH)
    if normalized is None:
        raise InvalidArcName
    return cleaned, normalized


def _clean_summary(value: object) -> str:
    if not isinstance(value, str):
        raise InvalidArc
    return clean_multiline(value)


def _clean_range(first: object, last: object, *, style: RangeStyle) -> WorkRange | None:
    if first is not None and not isinstance(first, RangeEnd):
        raise _range_error_for(style)
    if last is not None and not isinstance(last, RangeEnd):
        raise _range_error_for(style)
    try:
        return clean_work_range(first, last, style=style)
    except ValueError:
        raise _range_error_for(style) from None


def parse_arc_range(entry_kind: str, *, first_text: str, last_text: str) -> WorkRange | None:
    """Parse typed Từ / Đến boxes for a work kind (used by admin forms)."""
    style = arc_style_of(entry_kind)
    try:
        return read_range_ends(first_text, last_text, style=style)
    except ValueError:
        raise _range_error_for(style) from None


def check_arc_unique(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    name: str,
    exclude: UUID | None = None,
) -> None:
    """Refuse a duplicate stage name on the same work before saving (used by admin forms)."""
    _, normalized = clean_arc_name(name)
    existing = visible_children(
        WorkArc.objects.filter(entry_id=entry_id, normalized=normalized), mode=mode
    )
    if exclude is not None:
        existing = existing.exclude(pk=exclude)
    if existing.exists():
        raise DuplicateArc


def _range_columns(work_range: WorkRange | None) -> dict[str, Any]:
    if work_range is None:
        return {"first_group": 0, "first": None, "last_group": 0, "last": None}
    return {
        "first_group": 0 if work_range.first.group is None else work_range.first.group,
        "first": work_range.first.number,
        "last_group": 0 if work_range.last.group is None else work_range.last.group,
        "last": work_range.last.number,
    }


@contextmanager
def _unique_arc() -> Iterator[None]:
    try:
        with transaction.atomic():
            yield
    except IntegrityError:
        raise DuplicateArc from None


@transaction.atomic
def add_arc(
    entry_id: UUID,
    *,
    mode: PrivacyMode,
    name: str,
    first: RangeEnd | None = None,
    last: RangeEnd | None = None,
    summary: str = "",
) -> WorkArc:
    """Add a stage to a visible live work without stamping the work."""
    entry, style = _work_entry(entry_id, mode=mode)
    cleaned_name, normalized = clean_arc_name(name)
    cleaned_range = _clean_range(first, last, style=style)
    cleaned_summary = _clean_summary(summary)
    arc = WorkArc(
        entry=entry,
        name=cleaned_name,
        normalized=normalized,
        summary=cleaned_summary,
        **_range_columns(cleaned_range),
    )
    with _unique_arc():
        insert_record(arc)
    index_piece(arc)
    return arc


@transaction.atomic
def update_arc(arc_id: UUID, *, mode: PrivacyMode, changes: Mapping[str, object]) -> WorkArc:
    """Edit any field of a stage without stamping its work."""
    arc = get_arc(arc_id, mode=mode)
    if set(changes) - ARC_FIELDS:
        raise InvalidArc
    style = arc_style_of(arc.entry.kind)
    values: dict[str, Any] = {}
    if "name" in changes:
        cleaned_name, normalized = clean_arc_name(changes["name"])
        values["name"] = cleaned_name
        values["normalized"] = normalized
    if "summary" in changes:
        values["summary"] = _clean_summary(changes["summary"])
    if "first" in changes or "last" in changes:
        current_range = arc.work_range
        first_in = changes.get("first", None if current_range is None else current_range.first)
        last_in = changes.get("last", None if current_range is None else current_range.last)
        cleaned_range = _clean_range(first_in, last_in, style=style)
        values.update(_range_columns(cleaned_range))

    changed = [key for key, value in values.items() if getattr(arc, key) != value]
    if not changed:  # nothing changed: no write, no sync churn
        return arc
    for key in changed:
        setattr(arc, key, values[key])
    with _unique_arc():
        save_record(arc, fields=changed)
    index_piece(arc)
    return arc


@transaction.atomic
def remove_arc(arc_id: UUID, *, mode: PrivacyMode) -> None:
    """Delete a stage for good without stamping its work."""
    arc = get_arc(arc_id, mode=mode)
    delete_record(arc)
    index_piece(arc)
