"""Startup migration behavior on full disk and damaged databases
(docs/modules/sync.md → One status line (S10), What changes beside it)."""

from __future__ import annotations

from typing import Any

import pytest
from django.db import OperationalError

from apps.sync import adapters, services
from apps.sync.adapters import LiveDatabase
from config import startup

DISK_FULL = "Ổ đĩa của máy này gần đầy (còn dưới 1 GB). Dọn bớt ổ đĩa rồi thử lại."


@pytest.mark.parametrize("nearly_full", [True, False])
def test_migrate_data_on_whole_database_exits_with_disk_full_text_or_reraises(
    nearly_full: bool, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(adapters, "is_disk_nearly_full", lambda: nearly_full)
    monkeypatch.setattr(services, "look_at_database", lambda: LiveDatabase.WHOLE)

    def fail_migrate(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("database or disk is full")

    monkeypatch.setattr("django.core.management.call_command", fail_migrate)
    if nearly_full:
        with pytest.raises(SystemExit) as exited:
            startup.migrate_data()
        assert exited.value.code == DISK_FULL
    else:
        with pytest.raises(OperationalError, match="database or disk is full"):
            startup.migrate_data()


@pytest.mark.parametrize("nearly_full", [True, False])
def test_migrate_data_on_damaged_database_still_opens_restore_page(
    nearly_full: bool, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setattr(adapters, "is_disk_nearly_full", lambda: nearly_full)
    monkeypatch.setattr(services, "look_at_database", lambda: LiveDatabase.DAMAGED)

    def fail_migrate(*args: Any, **kwargs: Any) -> None:
        raise OperationalError("database disk image is malformed")

    monkeypatch.setattr("django.core.management.call_command", fail_migrate)
    with pytest.raises(SystemExit) as exited:
        startup.migrate_data()
    assert exited.value.code == services.ExitCode.OPEN_RESTORE
    assert "trang khôi phục sẽ mở lại" in capsys.readouterr().err
