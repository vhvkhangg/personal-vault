"""Automatic sync: at start and every 15 minutes in the real app, never a crash
(docs/modules/sync.md → Slice 4)."""

from __future__ import annotations

from datetime import UTC, datetime
from pathlib import Path

import pytest

from apps.fiction.tests.factories import make_fiction
from apps.sync import hooks, services
from apps.sync.models import Machine, ProblemKind, SyncProblem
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


@pytest.fixture
def order(keys: FakeKeys, drive: Path, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    """What the timer and a registered module did, on a machine that is set up."""
    keys.set(SECRET)
    services.set_machine_name("desktop")
    seen: list[str] = []
    monkeypatch.setattr(hooks, "_hooks", {})
    hooks.register(
        "synthetic",
        before_backup=lambda *, now: seen.append("backup"),
        before_install=lambda *, old, now: None,
        after_sync=lambda: seen.append("after"),
        notes=lambda *, mode: [],
    )
    return seen


@pytest.mark.django_db
def test_a_module_acts_after_the_sync_and_the_backup(order: list[str]) -> None:
    def sync(*, now: datetime) -> services.SyncResult:
        order.append("sync")
        return services.sync_now(now=now)

    SyncTimer(now=lambda: NOW, stop=_Stops(rounds=1), run=sync).loop()
    assert order == ["sync", "backup", "after"]


@pytest.mark.django_db
@pytest.mark.parametrize("error", [services.SyncFolderFailed(), RuntimeError("a bug")])
def test_a_module_acts_after_a_failed_sync(order: list[str], error: Exception) -> None:
    def broken(*, now: datetime) -> services.SyncResult:
        raise error

    SyncTimer(now=lambda: NOW, stop=_Stops(rounds=1), run=broken).loop()
    assert order == ["backup", "after"]


@pytest.mark.django_db
def test_a_sync_put_off_by_a_busy_machine_is_logged_and_is_no_problem(
    order: list[str], drive: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def busy(*, now: datetime) -> services.SyncResult:
        raise services.MachineBusy

    SyncTimer(now=lambda: NOW, stop=_Stops(rounds=1), run=busy).loop()
    assert caplog.messages == ["automatic sync put off: the machine is busy"]
    assert not SyncProblem.objects.exists()
    assert order == ["backup", "after"]
    assert len(list((drive.parent / "PV-Backup").iterdir())) == 1


@pytest.mark.django_db
def test_a_module_acts_after_a_failed_backup(order: list[str], drive: Path) -> None:
    (drive.parent / "PV-Backup").write_bytes(b"a file where the folder should be")
    SyncTimer(now=lambda: NOW, stop=_Stops(rounds=1)).loop()
    assert Machine.objects.get().backup_problem
    assert order[-1] == "after"
    assert order.count("after") == 1


@pytest.mark.django_db
def test_only_the_timer_lets_a_module_act_after_a_sync(order: list[str]) -> None:
    make_fiction()
    services.sync_now(now=NOW)
    services.backup_now(now=NOW)
    assert "after" not in order


@pytest.mark.django_db
def test_a_module_that_fails_never_ends_the_timer_nor_stops_the_next(
    order: list[str], drive: Path, caplog: pytest.LogCaptureFixture
) -> None:
    def broken() -> None:
        order.append("broken")
        raise OSError(f"cannot read {drive}")

    fine = hooks._hooks.pop("synthetic")
    hooks.register(
        "broken",
        before_backup=lambda *, now: None,
        before_install=lambda *, old, now: None,
        after_sync=broken,
        notes=lambda *, mode: [],
    )
    hooks._hooks["synthetic"] = fine
    stops = _Stops(rounds=2)
    SyncTimer(now=lambda: NOW, stop=stops).loop()
    assert [step for step in order if step != "backup"] == ["broken", "after"] * 2
    assert "OSError" in caplog.text
    assert str(drive) not in caplog.text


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
