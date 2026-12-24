"""Backup names and retention, based on local calendar days and months."""

from __future__ import annotations

import re
from datetime import date, datetime

MACHINE_NAME_MAX_LENGTH = 20
MACHINE_NAME_PATTERN = rf"[a-z0-9][a-z0-9-]{{0,{MACHINE_NAME_MAX_LENGTH - 1}}}"
_BACKUP_NAME = re.compile(rf"({MACHINE_NAME_PATTERN})-([0-9]{{8}}-[0-9]{{6}})\.bak\.age")
_TIMESTAMP = "%Y%m%d-%H%M%S"


def stamp(local: datetime) -> str:
    return f"{local:{_TIMESTAMP}}"


def backup_name(machine: str, local: datetime) -> str:
    return f"{machine}-{stamp(local)}.bak.age"


def parse_backup_name(name: str) -> tuple[str, datetime] | None:
    match = _BACKUP_NAME.fullmatch(name)
    if match is None:
        return None
    machine, stamp = match.groups()
    try:
        return machine, datetime.strptime(stamp, _TIMESTAMP)
    except ValueError:
        return None


def to_delete(names: list[str], *, machine: str) -> list[str]:
    days: set[date] = set()
    months: set[tuple[int, int]] = set()
    kept = 0
    obsolete = []
    for name in sorted(names, reverse=True):
        parsed = parse_backup_name(name)
        if parsed is None or parsed[0] != machine:
            continue
        day = parsed[1].date()
        month = day.year, day.month
        keep_newest = kept < 3
        keep_day = day not in days and len(days) < 14
        keep_month = month not in months and len(months) < 12
        if not (keep_newest or keep_day or keep_month):
            obsolete.append(name)
        kept += 1
        days.add(day)
        months.add(month)
    return obsolete
