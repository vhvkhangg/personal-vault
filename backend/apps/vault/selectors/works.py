"""Shared reads for stories and films: text lines and reading/watching runs
(docs/modules/vault.md → Reading and watching runs)."""

from __future__ import annotations

from collections.abc import Iterable
from uuid import UUID

from apps.vault.models import RunStatus, Work, WorkRun
from apps.vault.selectors.visibility import NotFoundError, get_entry, visible_children
from shared.privacy import PrivacyMode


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
