"""Strict API date and date-time parsing (docs/modules/small-gaps.md → 6. Dates in the API)."""

from __future__ import annotations

import ast
import json
from datetime import UTC, date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import pytest
from hypothesis import given
from hypothesis import strategies as st
from pydantic import BaseModel, TypeAdapter, ValidationError

from shared.api_date import DATE_MESSAGE, DATETIME_MESSAGE, ApiDate, ApiDateTime

DATE_ADAPTER: TypeAdapter[date] = TypeAdapter(ApiDate)
DATETIME_ADAPTER: TypeAdapter[datetime] = TypeAdapter(ApiDateTime)

SHARED_BAD: list[object] = [
    0,
    "0",
    1735430400,
    1.5,
    True,
    False,
    "",
    "2026-12",
    "29/12/2026",
    "2026-1-2",
    "2026-02-30",
    "0000-01-01",
    " 2026-12-29",
    "2026-12-29 ",
    "2026-12-29\n",
    "\uff12\uff10\uff12\uff16-\uff11\uff12-\uff12\uff19",
    "20261229",
    "2026-12-29" + "x" * 10_000,
    date(2026, 12, 29),
    datetime(2026, 12, 29, 8, 30),
]


def test_api_date_module_imports_no_django_or_apps() -> None:
    path = Path(__file__).resolve().parents[1] / "api_date.py"
    tree = ast.parse(path.read_text(encoding="utf-8"))
    modules = [node.module or "" for node in ast.walk(tree) if isinstance(node, ast.ImportFrom)] + [
        alias.name
        for node in ast.walk(tree)
        if isinstance(node, ast.Import)
        for alias in node.names
    ]
    assert all(module.split(".")[0] not in {"django", "apps", "config"} for module in modules)


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-29", date(2026, 12, 29)),
        ("2024-02-29", date(2024, 2, 29)),
        ("0001-01-01", date(1, 1, 1)),
    ],
)
def test_api_date_accepts_valid_iso_days(raw: str, expected: date) -> None:
    assert DATE_ADAPTER.validate_python(raw) == expected
    assert DATE_ADAPTER.validate_json(json.dumps(raw)) == expected


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("2026-12-29", datetime(2026, 12, 29, 0, 0)),
        ("2024-02-29", datetime(2024, 2, 29, 0, 0)),
        ("0001-01-01", datetime(1, 1, 1, 0, 0)),
        ("2026-12-29T08:30", datetime(2026, 12, 29, 8, 30)),
        ("2026-12-29T08:30:15", datetime(2026, 12, 29, 8, 30, 15)),
        ("2026-12-29T08:30Z", datetime(2026, 12, 29, 8, 30, tzinfo=UTC)),
        ("2026-12-29T08:30:15Z", datetime(2026, 12, 29, 8, 30, 15, tzinfo=UTC)),
        (
            "2026-12-29T08:30+07:00",
            datetime(2026, 12, 29, 8, 30, tzinfo=timezone(timedelta(hours=7))),
        ),
        (
            "2026-12-29T08:30:15+07:00",
            datetime(2026, 12, 29, 8, 30, 15, tzinfo=timezone(timedelta(hours=7))),
        ),
        (
            "2026-12-29T08:30-05:30",
            datetime(2026, 12, 29, 8, 30, tzinfo=timezone(-timedelta(hours=5, minutes=30))),
        ),
        (
            "2026-12-29T08:30:15-05:30",
            datetime(2026, 12, 29, 8, 30, 15, tzinfo=timezone(-timedelta(hours=5, minutes=30))),
        ),
    ],
)
def test_api_datetime_accepts_valid_iso_dates_and_times(raw: str, expected: datetime) -> None:
    parsed = DATETIME_ADAPTER.validate_python(raw)
    assert parsed == expected
    assert (parsed.tzinfo is None) is (expected.tzinfo is None)
    assert DATETIME_ADAPTER.validate_json(json.dumps(raw)) == expected


@pytest.mark.parametrize(
    "bad",
    [
        *SHARED_BAD,
        "2026-12-29T00:00",
        "2026-12-29T08:30Z",
    ],
)
def test_api_date_refuses_bad_values_with_fixed_message(bad: Any) -> None:
    with pytest.raises(ValidationError) as raised:
        DATE_ADAPTER.validate_python(bad)
    (error,) = raised.value.errors()
    assert error["msg"] == DATE_MESSAGE
    if isinstance(bad, (int, float, bool, str)):
        with pytest.raises(ValidationError) as json_raised:
            DATE_ADAPTER.validate_json(json.dumps(bad))
        assert json_raised.value.errors()[0]["msg"] == DATE_MESSAGE


@pytest.mark.parametrize(
    "bad",
    [
        *SHARED_BAD,
        "2026-12-29T08:30:15.5",
        "2026-12-29T08:30:15.123456Z",
        "2026-12-29T24:00",
        "2026-12-29T08:30+99:00",
        "2026-12-29T08:30+24:00",
        "2026-12-29T08:30+07:60",
        "2026-12-29 08:30",
        "2026-12-29Z",
        "2026-12-29t08:30",
        "2026-12-29T08:30z",
    ],
)
def test_api_datetime_refuses_bad_values_with_fixed_message(bad: Any) -> None:
    with pytest.raises(ValidationError) as raised:
        DATETIME_ADAPTER.validate_python(bad)
    (error,) = raised.value.errors()
    assert error["msg"] == DATETIME_MESSAGE
    if isinstance(bad, (int, float, bool, str)):
        with pytest.raises(ValidationError) as json_raised:
            DATETIME_ADAPTER.validate_json(json.dumps(bad))
        assert json_raised.value.errors()[0]["msg"] == DATETIME_MESSAGE


def test_error_message_never_echoes_sentinel_value() -> None:
    sentinel = "CANARY-PRIVATE-DATE"
    for adapter, expected in ((DATE_ADAPTER, DATE_MESSAGE), (DATETIME_ADAPTER, DATETIME_MESSAGE)):
        with pytest.raises(ValidationError) as raised:
            adapter.validate_python(sentinel)
        (error,) = raised.value.errors()
        assert error["msg"] == expected
        assert sentinel not in error["msg"]


def test_optional_fields_keep_null_and_missing_behaviour() -> None:
    class Sample(BaseModel):
        day: ApiDate | None = None
        moment: ApiDateTime | None = None

    assert Sample.model_validate({}) == Sample(day=None, moment=None)
    assert Sample.model_validate({"day": None, "moment": None}) == Sample(day=None, moment=None)
    with pytest.raises(ValidationError) as day_err:
        Sample.model_validate({"day": 0})
    assert day_err.value.errors()[0]["msg"] == DATE_MESSAGE
    with pytest.raises(ValidationError) as moment_err:
        Sample.model_validate({"moment": 0})
    assert moment_err.value.errors()[0]["msg"] == DATETIME_MESSAGE


@given(st.dates())
def test_any_real_day_round_trips_through_isoformat(day: date) -> None:
    text = day.isoformat()
    assert DATE_ADAPTER.validate_python(text) == day
    parsed_dt = DATETIME_ADAPTER.validate_python(text)
    assert parsed_dt == datetime(day.year, day.month, day.day)
    assert parsed_dt.tzinfo is None


@given(st.one_of(st.integers(), st.floats()))
def test_any_number_is_refused(value: int | float) -> None:
    for adapter, message in ((DATE_ADAPTER, DATE_MESSAGE), (DATETIME_ADAPTER, DATETIME_MESSAGE)):
        with pytest.raises(ValidationError) as raised:
            adapter.validate_python(value)
        assert raised.value.errors()[0]["msg"] == message
