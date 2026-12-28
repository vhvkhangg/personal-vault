"""Reads and pure formatting helpers for work stages (`WorkArc`, docs/modules/work-parts.md).

`vault` names no feature module: it inspects `Work` subclasses through Django's app
registry and uses their `group_word` / `part_word` class attributes.
"""

from __future__ import annotations

from collections.abc import Iterable
from decimal import Decimal
from uuid import UUID

from django.apps import apps as django_apps
from django.db.models import Case, IntegerField, OuterRef, QuerySet, Subquery, Value, When

from apps.vault.models import Entry, Work, WorkArc
from apps.vault.selectors.visibility import (
    PRIMARY_NAME,
    EntryNotFound,
    NotFoundError,
    entry_rows,
    get_entry,
    visible_children,
)
from shared.privacy import PrivacyMode
from shared.text import vietnamese_sort_key
from shared.work_place import RangeStyle, range_style, show_range

ARC_ENTRY_NAME = "pv_entry_name"  # annotation read by the admin list


class ArcNotFound(NotFoundError):
    """No stage with this id is visible in this mode."""


def work_model_of(kind: str) -> type[Work] | None:
    """The `Work` subclass for `kind`, or None if `kind` is not a work."""
    try:
        model = django_apps.get_model(kind)
    except LookupError, ValueError:
        return None
    return model if issubclass(model, Work) else None


def _work_kinds() -> list[str]:
    """Every entry kind whose model inherits both `Entry` and `Work`."""
    kinds: list[str] = []
    for model in django_apps.get_models():
        if issubclass(model, Work) and issubclass(model, Entry):
            kinds.append(model.entry_kind())
    return kinds


def arc_style_of(kind: str) -> RangeStyle:
    """Range rules for a work kind, resolved from its `group_word` and `part_word`."""
    model = work_model_of(kind)
    if model is None:
        raise ValueError(f"not a work kind: {kind!r}")
    return range_style(model.group_word, model.part_word)


def arc_range_text(arc: WorkArc) -> str:
    """Format a stage's range as the owner reads it, or '' when it has no range."""
    work_range = arc.work_range
    if work_range is None:
        return ""
    return show_range(work_range, style=arc_style_of(arc.entry.kind))


def arc_line(arc: WorkArc) -> str:
    """Format one stage line: 'Đại hội tông môn (chương 40 → 62)'."""
    range_text = arc_range_text(arc)
    return f"{arc.name} ({range_text})" if range_text else arc.name


def _arc_order_key(arc: WorkArc) -> tuple[bool, int, bool, Decimal, object, UUID]:
    """Order: by start, those without a range last; ties by name (Vietnamese order)."""
    has_range = arc.first_group > 0 or arc.first is not None
    return (
        not has_range,
        arc.first_group,
        arc.first is not None,
        Decimal("0") if arc.first is None else arc.first,
        vietnamese_sort_key(arc.name),
        arc.pk,
    )


def work_sections(work: Work, arcs: Iterable[WorkArc]) -> list[tuple[tuple[str, ...], str]]:
    """Long-form sections of a work for the assistant chunk index: summary, ideas, stages."""
    sections: list[tuple[tuple[str, ...], str]] = []
    if work.summary:
        sections.append((("Tóm tắt",), work.summary))
    if work.ideas:
        sections.append((("Ý tưởng để học",), work.ideas))
    for arc in arcs:
        label = arc_line(arc)
        sections.append((("Giai đoạn", label), arc.summary or label))
    return sections


def list_works(*, mode: PrivacyMode) -> QuerySet[Entry]:
    """Every visible live work entry with its primary name, for admin pickers."""
    return entry_rows(Entry.objects.filter(kind__in=_work_kinds()), mode=mode).order_by(
        PRIMARY_NAME, "pk"
    )


def list_arcs(entry_id: UUID, *, mode: PrivacyMode) -> list[WorkArc]:
    """Stages of a visible live work in order; non-works, hidden and trashed look like missing."""
    entry = get_entry(entry_id, mode=mode)
    if work_model_of(entry.kind) is None:
        raise EntryNotFound
    rows = visible_children(WorkArc.objects.select_related("entry").filter(entry=entry), mode=mode)
    return sorted(rows, key=_arc_order_key)


def get_arc(arc_id: UUID, *, mode: PrivacyMode) -> WorkArc:
    """One stage whose work is visible and live in `mode`; hidden and missing look alike."""
    arc = visible_children(
        WorkArc.objects.select_related("entry").filter(pk=arc_id), mode=mode
    ).first()
    if arc is None:
        raise ArcNotFound
    return arc


def list_arc_rows(*, mode: PrivacyMode) -> QuerySet[WorkArc]:
    """Every visible stage with its work's primary name, grouped by work and in range order."""
    entry = entry_rows(Entry.objects.filter(pk=OuterRef("entry")), mode=mode)
    arcs = visible_children(WorkArc.objects.select_related("entry"), mode=mode)
    return arcs.annotate(
        **{ARC_ENTRY_NAME: Subquery(entry.values(PRIMARY_NAME)[:1])},
        _no_range=Case(
            When(first_group=0, first__isnull=True, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
        _has_number=Case(
            When(first__isnull=False, then=Value(1)),
            default=Value(0),
            output_field=IntegerField(),
        ),
    ).order_by(
        ARC_ENTRY_NAME,
        "entry_id",
        "_no_range",
        "first_group",
        "_has_number",
        "first",
        "normalized",
        "id",
    )
