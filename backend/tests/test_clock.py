from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from shared.clock import local_text


def test_local_text_uses_the_given_zone() -> None:
    zone = ZoneInfo("Asia/Ho_Chi_Minh")
    assert local_text(datetime(2026, 6, 1, 20, 30, tzinfo=UTC), zone=zone) == "02/06/2026 03:30"
    assert local_text(None, zone=zone) == "—"
