"""Shared reads for stories and films: text lines and reading/watching runs
(docs/modules/vault.md → Reading and watching runs)."""

from __future__ import annotations

from collections.abc import Iterable, Mapping
from uuid import UUID

from django.db.models import OuterRef, QuerySet, Subquery

from apps.vault.models import Entry, RunStatus, Work, WorkRun
from apps.vault.selectors.visibility import (
    PRIMARY_NAME,
    NotFoundError,
    entry_rows,
    get_entry,
    visible_children,
)
from shared import partial_date
from shared.privacy import PrivacyMode

RUN_ENTRY_NAME = "pv_entry_name"  # annotation read by the admin list


class RunNotFound(NotFoundError):
    """No reading or watching run with this id is visible in this mode."""


def work_lines(work: Work) -> list[tuple[str, str]]:
    lines = [
        ("Quốc gia", work.country.name_vi if work.country else ""),
        ("Ngôn ngữ gốc", work.original_language.name_vi if work.original_language else ""),
        ("Năm", str(work.year) if work.year is not None else ""),
        ("Trạng thái phát hành", work.get_release_status_display()),
        ("Trạng thái", work.get_status_display()),
    ]
    return [(label, value) for label, value in lines if value]


def in_run_order(runs: Iterable[WorkRun]) -> list[WorkRun]:
    """Undated first, dated by start (end when no start) then end, open last; ties by add order."""
    return sorted(
        runs,
        key=lambda run: (
            run.status == RunStatus.IN_PROGRESS,
            run.started_on or run.ended_on,
            run.ended_on,
            run.id,
        ),
    )


def _run_dates(run: WorkRun) -> str:
    start = partial_date.show(run.started_on)
    end = partial_date.show(run.ended_on)
    if start and end:
        return start if start == end else f"{start} → {end}"
    if end:
        return end
    if start:
        return f"từ {start}" if run.status == RunStatus.IN_PROGRESS else f"{start} → không rõ"
    return "không rõ ngày"


def _run_body(run: WorkRun, *, labels: Mapping[str, str], note_max: int | None = None) -> str:
    parts = [_run_dates(run), labels.get(run.status, run.status)]
    note = run.note
    if note:
        if note_max is not None and len(note) > note_max:
            note = note[:note_max] + "…"
        parts.append(note)
    return " · ".join(parts)


def run_text(
    number: int,
    run: WorkRun,
    *,
    labels: Mapping[str, str],
    note_max: int | None = None,
) -> str:
    """Format one run as the owner reads it: 'Lần 1: 2019 → 05/2020 · Đã đọc · …'."""
    return f"Lần {number}: {_run_body(run, labels=labels, note_max=note_max)}"


def run_lines(runs: Iterable[WorkRun]) -> list[tuple[str, str]]:
    """Run lines for the assistant's entry text, with generic labels and whole notes."""
    labels = dict(RunStatus.choices)
    return [
        (f"Lần đọc/xem {number}", _run_body(run, labels=labels))
        for number, run in enumerate(runs, start=1)
    ]


def runs_by_entry(entries: QuerySet[Entry], *, mode: PrivacyMode) -> dict[UUID, list[WorkRun]]:
    """Runs of each visible live entry in `entries`, in run order, in one query."""
    runs = visible_children(WorkRun.objects.filter(entry__in=entries.values("pk")), mode=mode)
    grouped: dict[UUID, list[WorkRun]] = {}
    for run in runs:
        grouped.setdefault(run.entry_id, []).append(run)
    return {entry_id: in_run_order(items) for entry_id, items in grouped.items()}


def list_run_rows(*, mode: PrivacyMode) -> QuerySet[WorkRun]:
    """Every visible run with its entry's primary name and entry row, in one query (admin)."""
    entry = entry_rows(Entry.objects.filter(pk=OuterRef("entry")), mode=mode)
    runs = visible_children(WorkRun.objects.select_related("entry"), mode=mode)
    return runs.annotate(**{RUN_ENTRY_NAME: Subquery(entry.values(PRIMARY_NAME)[:1])})


def list_runs(entry_id: UUID, *, mode: PrivacyMode) -> list[WorkRun]:
    """Runs of a visible live entry in order; hidden and trashed look like missing."""
    entry = get_entry(entry_id, mode=mode)
    return in_run_order(visible_children(WorkRun.objects.filter(entry=entry), mode=mode))


def get_run(run_id: UUID, *, mode: PrivacyMode) -> WorkRun:
    """One run whose entry is visible and live in `mode`; hidden and missing look alike."""
    run = visible_children(
        WorkRun.objects.select_related("entry").filter(pk=run_id), mode=mode
    ).first()
    if run is None:
        raise RunNotFound
    return run
