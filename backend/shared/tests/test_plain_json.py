from __future__ import annotations

import json
from datetime import UTC, date, datetime
from decimal import Decimal
from uuid import UUID

import pytest

from shared.plain_json import encode


def test_stored_values_are_written_as_text_never_as_python_objects() -> None:
    at = datetime(2026, 6, 1, 9, 0, tzinfo=UTC)
    values = [UUID(int=1), Decimal("10.7723"), at, date(2026, 12, 20)]
    assert json.loads(json.dumps(values, default=encode)) == [
        "00000000-0000-0000-0000-000000000001",
        "10.7723",
        at.isoformat(),
        "2026-12-20",
    ]


def test_a_value_of_another_kind_is_refused() -> None:
    with pytest.raises(TypeError):
        encode(object())
