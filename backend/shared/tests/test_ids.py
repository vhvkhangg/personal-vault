import uuid
from datetime import UTC, datetime

import pytest

from shared.ids import SEED_REV, made_at, new_id, next_rev


def test_new_id_is_uuid_version_7() -> None:
    assert new_id().version == 7


def test_new_ids_are_unique_and_time_ordered() -> None:
    ids = [new_id() for _ in range(1000)]
    assert len(set(ids)) == len(ids)
    assert ids == sorted(ids)


def test_made_at_reads_the_utc_moment_inside_a_uuidv7() -> None:
    before = datetime.now(tz=UTC)
    value = new_id()
    after = datetime.now(tz=UTC)
    moment = made_at(value)
    assert moment is not None
    assert moment.tzinfo == UTC
    assert before.replace(microsecond=(before.microsecond // 1000) * 1000) <= moment <= after

    # 2026-12-25 12:40:00.123 UTC (19:40 in Vietnam).
    expected = datetime(2026, 12, 25, 12, 40, 0, 123_000, tzinfo=UTC)
    ms = int(expected.timestamp() * 1000)
    crafted = uuid.UUID(int=(ms << 80) | (7 << 76) | (0b10 << 62) | 1)
    assert crafted.version == 7
    assert made_at(crafted) == expected
    assert made_at(SEED_REV) == datetime(1970, 1, 1, tzinfo=UTC)


@pytest.mark.parametrize(
    "other",
    [
        uuid.uuid4(),
        uuid.uuid1(),
        uuid.uuid5(uuid.NAMESPACE_DNS, "example.test"),
        uuid.UUID(int=0),
    ],
)
def test_made_at_returns_none_for_other_uuid_versions(other: uuid.UUID) -> None:
    assert made_at(other) is None


def test_next_rev_is_deterministic_uuidv7_and_differs_from_base_and_other_inputs() -> None:
    base = new_id()
    other_base = new_id()
    first = next_rev(base, "not_duplicate")
    again = next_rev(base, "not_duplicate")
    different_change = next_rev(base, "other_change")
    different_base = next_rev(other_base, "not_duplicate")

    assert first == again
    assert first.version == 7
    assert first.variant == uuid.RFC_4122
    assert first.bytes[:6] == base.bytes[:6]
    assert made_at(first) == made_at(base)
    assert first != base
    assert first != different_change
    assert first != different_base
