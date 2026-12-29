"""Partial dates: a year, a month or a day, stored as short ISO text
(docs/modules/vault.md → Reading runs; docs/modules/location.md → Rules → Last visit).

Stored form: ``""``, ``"YYYY"``, ``"YYYY-MM"`` or ``"YYYY-MM-DD"`` (ASCII digits,
zero-padded, year >= 1900, real calendar date). The owner types ``12/05/2019``,
``5/2019`` or ``2019`` (day first; ISO is accepted too) and reads it back in that form.
"""

from __future__ import annotations

import calendar
import re
from datetime import date
from typing import TYPE_CHECKING, Any

from django.core.exceptions import ValidationError
from django.db import models

if TYPE_CHECKING:
    _CharFieldBase = models.CharField[str, str]
else:
    _CharFieldBase = models.CharField

MIN_YEAR = 1900
INVALID_DATE_MESSAGE = (
    "Ngày ghi như 12/05/2019, 05/2019 hoặc 2019, từ năm 1900 đến hôm nay; để trống nếu không nhớ."
)

_YEAR_RE = re.compile(r"([0-9]{4})")
_SLASH_MONTH_RE = re.compile(r"([0-9]{1,2})/([0-9]{4})")
_SLASH_DAY_RE = re.compile(r"([0-9]{1,2})/([0-9]{1,2})/([0-9]{4})")
_ISO_MONTH_RE = re.compile(r"([0-9]{4})-([0-9]{1,2})")
_ISO_DAY_RE = re.compile(r"([0-9]{4})-([0-9]{1,2})-([0-9]{1,2})")
_STORED_RE = re.compile(r"([0-9]{4})(?:-([0-9]{2})(?:-([0-9]{2}))?)?")


def _check(year: int, month: int | None, day: int | None) -> None:
    if year < MIN_YEAR:
        raise ValueError("year before 1900")
    if month is None:
        return
    if not 1 <= month <= 12:
        raise ValueError("month out of range")
    if day is None:
        return
    date(year, month, day)  # checks real calendar date, including leap years


def _stored_parts(value: str) -> tuple[int, int | None, int | None]:
    match = _STORED_RE.fullmatch(value)
    if match is None:
        raise ValueError("not a stored partial date")
    year = int(match.group(1))
    month = int(match.group(2)) if match.group(2) is not None else None
    day = int(match.group(3)) if match.group(3) is not None else None
    _check(year, month, day)
    return year, month, day


def parse(text: str) -> str:
    """Turn a typed date into its stored short ISO form, or ``""`` when blank."""
    cleaned = text.strip()
    if not cleaned:
        return ""
    year: int
    month: int | None = None
    day: int | None = None
    if match := _YEAR_RE.fullmatch(cleaned):
        year = int(match.group(1))
    elif match := _SLASH_MONTH_RE.fullmatch(cleaned):
        month, year = int(match.group(1)), int(match.group(2))
    elif match := _SLASH_DAY_RE.fullmatch(cleaned):
        day, month, year = int(match.group(1)), int(match.group(2)), int(match.group(3))
    elif match := _ISO_MONTH_RE.fullmatch(cleaned):
        year, month = int(match.group(1)), int(match.group(2))
    elif match := _ISO_DAY_RE.fullmatch(cleaned):
        year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    else:
        raise ValueError("not a partial date")
    _check(year, month, day)
    if month is None:
        return f"{year:04d}"
    if day is None:
        return f"{year:04d}-{month:02d}"
    return f"{year:04d}-{month:02d}-{day:02d}"


def show(value: str) -> str:
    """Format a stored partial date as ``12/05/2019``, ``05/2019`` or ``2019``."""
    if not value:
        return ""
    year, month, day = _stored_parts(value)
    if month is None:
        return f"{year:04d}"
    if day is None:
        return f"{month:02d}/{year:04d}"
    return f"{day:02d}/{month:02d}/{year:04d}"


def first_day(value: str) -> date:
    """The earliest real day a stored partial date can mean."""
    year, month, day = _stored_parts(value)
    return date(year, month or 1, day or 1)


def last_day(value: str) -> date:
    """The latest real day a stored partial date can mean."""
    year, month, day = _stored_parts(value)
    if month is None:
        return date(year, 12, 31)
    if day is None:
        return date(year, month, calendar.monthrange(year, month)[1])
    return date(year, month, day)


def validate_stored(value: str) -> None:
    """Refuse anything not already in stored form (received sync bundles go through here)."""
    if not value:
        return
    try:
        _stored_parts(value)
    except ValueError:
        raise ValidationError(INVALID_DATE_MESSAGE, code="invalid") from None


class PartialDateField(_CharFieldBase):
    """A ``CharField`` that stores a partial date in short ISO form."""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        kwargs.setdefault("max_length", 10)
        kwargs.setdefault("blank", True)
        kwargs.setdefault("default", "")
        # Set before `super().__init__`: `CharField.__init__` caches `self.validators`.
        self.default_validators = [validate_stored]
        super().__init__(*args, **kwargs)
