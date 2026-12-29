"""Strict ISO text date and date-time types for the HTTP API
(docs/modules/small-gaps.md → 6. Dates in the API).

Pydantic's default `date`/`datetime` parsers accept Unix timestamps such as `0`
and `"0"` as 1970-01-01. These types accept only ASCII ISO text and return a
fixed Vietnamese message that never echoes the rejected value.
"""

from __future__ import annotations

import re
from datetime import UTC, date, datetime, timedelta, timezone
from typing import Annotated

from pydantic import BeforeValidator
from pydantic_core import PydanticCustomError

DATE_MESSAGE = "Ngày ghi như 2026-12-29."
DATETIME_MESSAGE = "Ngày ghi như 2026-12-29 hoặc 2026-12-29T08:30."

_DATE_LEN = 10
_DATETIME_MIN_LEN = 10
_DATETIME_MAX_LEN = 25

_DATE_RE = re.compile(r"([0-9]{4})-([0-9]{2})-([0-9]{2})")
_DATETIME_RE = re.compile(
    r"([0-9]{4})-([0-9]{2})-([0-9]{2})"
    r"(?:T([0-9]{2}):([0-9]{2})(?::([0-9]{2}))?(Z|([+-])([0-9]{2}):([0-9]{2}))?)?"
)


def _parse_date(value: object) -> date:
    if not isinstance(value, str) or len(value) != _DATE_LEN:
        raise PydanticCustomError("api_date", DATE_MESSAGE)
    match = _DATE_RE.fullmatch(value)
    if match is None:
        raise PydanticCustomError("api_date", DATE_MESSAGE)
    try:
        return date(int(match.group(1)), int(match.group(2)), int(match.group(3)))
    except ValueError:
        raise PydanticCustomError("api_date", DATE_MESSAGE) from None


def _parse_datetime(value: object) -> datetime:
    if not isinstance(value, str) or not _DATETIME_MIN_LEN <= len(value) <= _DATETIME_MAX_LEN:
        raise PydanticCustomError("api_datetime", DATETIME_MESSAGE)
    match = _DATETIME_RE.fullmatch(value)
    if match is None:
        raise PydanticCustomError("api_datetime", DATETIME_MESSAGE)
    year, month, day = int(match.group(1)), int(match.group(2)), int(match.group(3))
    if match.group(4) is None:
        hour = minute = second = 0
        tz: timezone | None = None
    else:
        hour, minute = int(match.group(4)), int(match.group(5))
        second = int(match.group(6)) if match.group(6) is not None else 0
        zone_text = match.group(7)
        if zone_text is None:
            tz = None
        elif zone_text == "Z":
            tz = UTC
        else:
            tz_hour, tz_minute = int(match.group(9)), int(match.group(10))
            if tz_hour > 23 or tz_minute > 59:
                raise PydanticCustomError("api_datetime", DATETIME_MESSAGE)
            sign = 1 if match.group(8) == "+" else -1
            tz = timezone(sign * timedelta(hours=tz_hour, minutes=tz_minute))
    try:
        return datetime(year, month, day, hour, minute, second, tzinfo=tz)
    except ValueError:
        raise PydanticCustomError("api_datetime", DATETIME_MESSAGE) from None


ApiDate = Annotated[date, BeforeValidator(_parse_date)]
ApiDateTime = Annotated[datetime, BeforeValidator(_parse_datetime)]
