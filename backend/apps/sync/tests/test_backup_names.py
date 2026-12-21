from datetime import datetime

import pytest

from apps.sync import backups


def test_backup_name_round_trips_a_hyphenated_machine_and_local_time() -> None:
    local = datetime(2026, 12, 8, 0, 1, 2)
    name = backups.backup_name("my-laptop", local)
    assert name == "my-laptop-20261208-000102.bak.age"
    assert backups.parse_backup_name(name) == ("my-laptop", local)


@pytest.mark.parametrize(
    "name",
    [
        "Laptop-20261208-000102.bak.age",
        "desktop-20260230-000102.bak.age",
        "desktop-20261208-240102.bak.age",
        "desktop-20261208-000102.bak.age.tmp",
        "desktop-20261208-000102.BAK.age",
        "../desktop-20261208-000102.bak.age",
        "desktop-000001.age",
    ],
)
def test_malformed_backup_names_are_ignored(name: str) -> None:
    assert backups.parse_backup_name(name) is None


def test_retention_unions_fourteen_days_with_twelve_months_with_backups() -> None:
    newest = "desktop-20261228-090000.bak.age"
    same_day_kept = [
        "desktop-20261228-085959.bak.age",
        "desktop-20261228-085958.bak.age",
    ]
    within_fourteen_days = [
        *(f"desktop-202612{day:02d}-090000.bak.age" for day in range(21, 28)),
        *(f"desktop-202611{day:02d}-090000.bak.age" for day in range(20, 26)),
    ]
    monthly = [f"desktop-2026{month:02d}12-090000.bak.age" for month in range(1, 11)]
    obsolete = [
        "desktop-20251212-090000.bak.age",
        "desktop-20261119-090000.bak.age",
        "desktop-20261228-080000.bak.age",
    ]
    unrelated = ["laptop-20251212-090000.bak.age", "desktop-000001.age", "desktop.bak.age"]
    names = [*obsolete, *unrelated, *within_fourteen_days, *monthly, *same_day_kept, newest]
    assert set(backups.to_delete(names, machine="desktop")) == set(obsolete)
    assert backups.to_delete([newest], machine="desktop") == []


def test_retention_keeps_three_newest_files_today_besides_days_and_months() -> None:
    today = [f"desktop-20261228-09000{second}.bak.age" for second in range(5)]
    earlier_day = ["desktop-20261227-090000.bak.age", "desktop-20261227-080000.bak.age"]
    earlier_month = ["desktop-20260110-090000.bak.age", "desktop-20260110-080000.bak.age"]
    foreign = [f"laptop-20261228-09000{second}.bak.age" for second in range(5)]
    names = [*today, *earlier_day, *earlier_month, *foreign]
    assert set(backups.to_delete(names, machine="desktop")) == {
        "desktop-20261228-090000.bak.age",
        "desktop-20261228-090001.bak.age",
        "desktop-20261227-080000.bak.age",
        "desktop-20260110-080000.bak.age",
    }
