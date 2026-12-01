"""Automatic sync: at start and every 15 minutes in the real app, never a crash
(docs/modules/sync.md → Slice 4)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.sync import services
from apps.sync.models import ProblemKind, SyncProblem
from apps.sync.tests.fakes import FakeKeys
from apps.sync.tests.laptop import SECRET
from apps.sync.timer import INTERVAL_SECONDS, SyncTimer

NOW = datetime(2026, 12, 1, 9, tzinfo=UTC)


class _Stops:
    """A stop signal that lets the loop wait `rounds` times, then stops it."""

    def __init__(self, rounds: int) -> None:
        self.rounds, self.waits = rounds, []  # type: ignore[var-annotated]

    def wait(self, timeout: float) -> bool:
        self.waits.append(timeout)
        return len(self.waits) >= self.rounds


@pytest.mark.django_db
def test_the_timer_syncs_at_start_and_then_every_interval(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    make_fiction()
    stops = _Stops(rounds=2)
    SyncTimer(now=lambda: NOW, stop=stops).loop()
    assert (drive / "desktop-000001.age").exists()  # the first run, at start
    assert stops.waits == [INTERVAL_SECONDS, INTERVAL_SECONDS]  # two runs, then stopped
    assert INTERVAL_SECONDS == 15 * 60


@pytest.mark.django_db
def test_a_failed_run_is_kept_as_a_problem_never_a_crash(keys: FakeKeys, drive: Path) -> None:
    def broken(*, now: datetime) -> services.SyncResult:
        raise RuntimeError("a bug")

    SyncTimer(now=lambda: NOW, stop=_Stops(rounds=1), run=broken).loop()
    problem = SyncProblem.objects.get()
    assert problem.kind == ProblemKind.UNEXPECTED


@pytest.mark.django_db
def test_a_good_run_clears_an_earlier_failure(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    services.note_unexpected_failure(now=NOW)
    SyncTimer(now=lambda: NOW, stop=_Stops(rounds=1)).loop()
    assert not SyncProblem.objects.exists()


@pytest.mark.django_db
def test_one_sync_at_a_time(keys: FakeKeys, drive: Path) -> None:
    keys.set(SECRET)
    services.set_machine_name("desktop")
    tried: list[bool] = []
    real_get = keys.get

    def get_while_syncing() -> str | None:
        """A second sync starts while the first one reads the passphrase."""
        if not tried:
            tried.append(True)
            with pytest.raises(services.SyncBusy):
                services.sync_now(now=NOW)
        return real_get()

    keys.get = get_while_syncing  # type: ignore[method-assign]
    services.sync_now(now=NOW)
    assert tried
    services.sync_now(now=NOW)  # free again once the first one ended


@pytest.mark.django_db
def test_a_machine_not_set_up_is_not_a_problem(keys: FakeKeys, drive: Path) -> None:
    SyncTimer(now=lambda: NOW, stop=_Stops(rounds=1)).loop()
    assert not SyncProblem.objects.exists()


def test_only_real_use_syncs_by_itself() -> None:
    from django.conf import settings

    assert settings.SYNC_AUTOMATIC is False  # tests
    # Read, not imported: apps never import `config` (import-linter).
    base = Path(__file__).resolve().parents[3] / "config/settings"
    assert "SYNC_AUTOMATIC = True" in (base / "prod.py").read_text("utf-8")
    assert "SYNC_AUTOMATIC" not in (base / "dev.py").read_text("utf-8")
