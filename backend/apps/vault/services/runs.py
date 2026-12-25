"""Reading and watching runs for stories and films
(docs/modules/vault.md → Reading and watching runs).

A run is a child record of its entry: writes resolve the entry or run through the
mode-aware selectors and stamp the entry through `save_with_stamp`.
"""

from __future__ import annotations

import unicodedata
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date, datetime
from uuid import UUID

from django.apps import apps as django_apps
from django.db import transaction
from django.utils import timezone

from apps.vault.models import (
    OPEN_RUN_HAS_END_MESSAGE,
    SECOND_OPEN_RUN_MESSAGE,
    Entry,
    RunStatus,
    Work,
    WorkRun,
)
from apps.vault.selectors import VaultError, get_entry, get_run, visible_children
from apps.vault.services.core import save_with_stamp
from shared import partial_date
from shared.privacy import PrivacyMode

RUN_FIELDS = frozenset({"status", "started_on", "ended_on", "note"})


class InvalidRun(VaultError, ValueError):
    """Base error for an invalid run: missing/unknown status, wrong type or unknown key."""

    public_message = "Chọn kết quả cho lần đọc/xem này."


class InvalidRunDate(InvalidRun):
    """A run date that cannot be read, is before 1900, or is after today (Vietnam time)."""

    public_message = partial_date.INVALID_DATE_MESSAGE


class RunDatesReversed(InvalidRun):
    """Start date is certainly after end date."""

    public_message = "Ngày bắt đầu không được sau ngày kết thúc."


class OpenRunHasEnd(InvalidRun):
    """An in-progress run cannot carry an end date."""

    public_message = OPEN_RUN_HAS_END_MESSAGE


class SecondOpenRun(InvalidRun):
    """An entry may have at most one in-progress run at a time."""

    public_message = SECOND_OPEN_RUN_MESSAGE


class NotAWork(VaultError):
    """Only stories and films (subclasses of `Work`) can keep reading/watching runs."""

    public_message = "Chỉ truyện và phim ghi được lần đọc, lần xem."


@dataclass(frozen=True)
class RunData:
    """One reading or watching run; dates as typed (`None` = "")."""

    status: str
    started_on: str | None = ""
    ended_on: str | None = ""
    note: str | None = ""


def _is_work(kind: str) -> bool:
    try:
        model = django_apps.get_model(kind)
    except LookupError, ValueError:
        return False
    return issubclass(model, Work)


def _work_entry(entry_id: UUID, *, mode: PrivacyMode) -> Entry:
    entry = get_entry(entry_id, mode=mode)
    if not _is_work(entry.kind):
        raise NotAWork
    return entry


def _checked_date(value: object, *, today: date) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidRun
    try:
        stored = partial_date.parse(value)
    except ValueError:
        raise InvalidRunDate from None
    if stored and partial_date.first_day(stored) > today:
        raise InvalidRunDate
    return stored


def _checked_note(value: object) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise InvalidRun
    return unicodedata.normalize("NFC", value).strip()


def _checked_fields(
    *, status: object, started_on: object, ended_on: object, note: object, now: datetime
) -> dict[str, str]:
    if not isinstance(status, str) or status not in RunStatus.values:
        raise InvalidRun
    today = timezone.localdate(now)
    cleaned_start = _checked_date(started_on, today=today)
    cleaned_end = _checked_date(ended_on, today=today)
    cleaned_note = _checked_note(note)
    if status == RunStatus.IN_PROGRESS and cleaned_end:
        raise OpenRunHasEnd
    if (
        cleaned_start
        and cleaned_end
        and partial_date.first_day(cleaned_start) > partial_date.last_day(cleaned_end)
    ):
        raise RunDatesReversed
    return {
        "status": str(status),
        "started_on": cleaned_start,
        "ended_on": cleaned_end,
        "note": cleaned_note,
    }


def check_run(run: RunData, *, now: datetime) -> RunData:
    """Parse and check one run; forms and imports reuse this."""
    values = _checked_fields(
        status=run.status,
        started_on=run.started_on,
        ended_on=run.ended_on,
        note=run.note,
        now=now,
    )
    return RunData(**values)


def check_open_run(entry_id: UUID, *, mode: PrivacyMode, exclude: UUID | None = None) -> None:
    """Refuse a second open run on the same entry."""
    runs = visible_children(
        WorkRun.objects.filter(entry_id=entry_id, status=RunStatus.IN_PROGRESS), mode=mode
    )
    if exclude is not None:
        runs = runs.exclude(pk=exclude)
    if runs.exists():
        raise SecondOpenRun


@transaction.atomic
def add_run(entry_id: UUID, *, mode: PrivacyMode, now: datetime, run: RunData) -> WorkRun:
    entry = _work_entry(entry_id, mode=mode)
    checked = check_run(run, now=now)
    if checked.status == RunStatus.IN_PROGRESS:
        check_open_run(entry.pk, mode=mode)
    created = WorkRun.objects.create(entry=entry, **vars(checked))
    save_with_stamp(entry, now=now, fields=[])
    return created


@transaction.atomic
def update_run(
    run_id: UUID, *, mode: PrivacyMode, now: datetime, changes: Mapping[str, object]
) -> WorkRun:
    run = get_run(run_id, mode=mode)
    if set(changes) - RUN_FIELDS:
        raise InvalidRun
    status = changes.get("status", run.status)
    started_on = changes.get("started_on", run.started_on)
    if "ended_on" in changes:
        ended_on: object = changes["ended_on"]
    elif status == RunStatus.IN_PROGRESS:
        ended_on = ""
    else:
        ended_on = run.ended_on
    note = changes.get("note", run.note)
    values = _checked_fields(
        status=status, started_on=started_on, ended_on=ended_on, note=note, now=now
    )
    if values["status"] == RunStatus.IN_PROGRESS:
        check_open_run(run.entry_id, mode=mode, exclude=run.pk)
    changed = [key for key, value in values.items() if getattr(run, key) != value]
    if not changed:  # nothing changed: no write, no sync churn
        return run
    for key in changed:
        setattr(run, key, values[key])
    run.save(update_fields=changed)
    save_with_stamp(run.entry, now=now, fields=[])
    return run


@transaction.atomic
def remove_run(run_id: UUID, *, mode: PrivacyMode, now: datetime) -> None:
    run = get_run(run_id, mode=mode)
    entry = run.entry
    run.delete()
    save_with_stamp(entry, now=now, fields=[])
